"""Real PDF rendering/export regression tests; vision is deterministic and offline."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from redaction_mcp import engine as redaction, server
from redaction_mcp.vision import VisionResponseTruncated

ACTUAL_VISUAL_REVIEW = redaction._review_visible_regions
DETECTION = json.dumps({'redactions': [{'type': 'private_name', 'bbox': [0.2, 0.2, 0.7, 0.55],
                                      'value': 'Synthetic Private Value'}], 'uncertain': False})


def source_pdf(kind):
    stream = io.BytesIO()
    canvas = Canvas(stream, pagesize=(200, 300) if kind == 'rotated' else (200, 200))
    canvas.setAuthor('Synthetic Private Metadata')
    for page_kind in (('electronic', 'scan') if kind == 'mixed' else (kind,)):
        if page_kind in ('scan', 'hybrid'):
            image = Image.new('RGB', (400, 400), 'white')
            ImageDraw.Draw(image).text((80, 120), 'Synthetic private value', fill='red')
            canvas.drawImage(ImageReader(image), 0, 0, width=200, height=200)
        if page_kind in ('electronic', 'hybrid', 'rotated', 'broken_text'):
            text = canvas.beginText(40, 120)
            if page_kind == 'hybrid':
                text.setTextRenderMode(3)  # Invisible searchable layer over a scan.
            text.textLine('Synthetic Private Value')
            canvas.drawText(text)
        if page_kind == 'form':
            canvas.acroForm.textfield(name='private', value='Synthetic Private Value',
                                     x=40, y=100, width=100, height=30)
        canvas.drawString(5, 10, 'PUBLIC FOOTER')
        canvas.showPage()
    canvas.save()
    content = stream.getvalue()
    if kind == 'rotated':
        writer = PdfWriter()
        writer.add_page(PdfReader(io.BytesIO(content)).pages[0].rotate(90))
        stream = io.BytesIO()
        writer.write(stream)
        content = stream.getvalue()
    return content


async def redact_file(workspace, path, *, password=None, output_path=None):
    async def read_pdf(source):
        return (workspace / source.lstrip("/")).read_bytes()

    async def save_pdf(destination, content):
        path = workspace / destination.as_posix().lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return destination.as_posix()

    transfer = SimpleNamespace(read_pdf=read_pdf, save_pdf=save_pdf)
    args = {"path": path, "guid": "test-session", "password": password, "output_path": output_path}
    with patch.object(server, "WorkspaceTransfer", return_value=transfer):
        result = await server.mcp.call_tool("redact_pdf_personal_data", args)
    if isinstance(result, tuple):
        result, _ = result
    assert len(result) == 1
    response = json.loads(result[0].text)
    if response["artifact_created"]:
        response["output_path"] = workspace / response["output_path"].lstrip("/")
    return response


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    monkeypatch.setenv("REDACTION_UNCERTAIN_PAGE_POLICY", "preview")
    monkeypatch.delenv("REDACTION_REVIEW_CROPS", raising=False)
    monkeypatch.setattr(server.VisionConfig, 'from_env', lambda: SimpleNamespace())
    monkeypatch.setattr(server, '_render_lock', asyncio.Lock())
    vision = AsyncMock(return_value=DETECTION)
    monkeypatch.setattr(redaction, 'ask_vision', vision)
    monkeypatch.setattr(redaction, '_ocr_boxes', lambda image: ([], ''))
    monkeypatch.setattr(redaction, '_review_visible_regions', AsyncMock(return_value=([], False)))
    return workspace, vision


@pytest.mark.parametrize('kind', ['scan', 'electronic', 'hybrid', 'mixed', 'rotated', 'form', 'broken_text'])
def test_redaction_bakes_masks_into_all_pdf_types(prepared, monkeypatch, kind):
    workspace, vision = prepared
    original = source_pdf(kind)
    (workspace / 'source.pdf').write_bytes(original)
    if kind == 'broken_text':
        # An input text extractor can be unusable; rendering must not call it.
        import pypdf
        read_pdf = pypdf.PdfReader
        def reject_input_parser(stream, *args, **kwargs):
            if hasattr(stream, 'getvalue') and stream.getvalue() == original:
                raise ValueError('Unusable input text layer')
            return read_pdf(stream, *args, **kwargs)
        monkeypatch.setattr(pypdf, 'PdfReader', reject_input_parser)
    result = asyncio.run(redact_file(workspace, 'source.pdf'))
    assert result['status'] == 'review_required'
    assert result['artifact_created'] and result['redaction_applied']
    assert not result['verified']
    assert result['processing_mode'] == 'rendered_pages'
    expected_pages = 2 if kind == 'mixed' else 1
    assert result['pages'] == expected_pages
    assert vision.await_count == expected_pages
    if kind == 'form':
        # The model must actually receive the filled widget, not a blank page.
        sent = Image.open(io.BytesIO(vision.await_args.args[1])).convert('L')
        field = sent.crop((int(sent.width * .22), int(sent.height * .35),
                           int(sent.width * .65), int(sent.height * .50)))
        assert field.getextrema()[0] < 100
    assert (workspace / 'source.pdf').read_bytes() == original
    output = result['output_path']
    reader = PdfReader(output)
    assert len(reader.pages) == expected_pages
    if kind == 'rotated':
        assert abs(float(reader.pages[0].mediabox.width) - 300) < 1
        assert abs(float(reader.pages[0].mediabox.height) - 200) < 1
    assert not reader.get_fields()
    assert 'Synthetic Private Metadata' not in str(reader.metadata)
    for page in reader.pages:
        assert not page.extract_text().strip()
        assert not page.get('/Annots')
        image = page.images[0].image.convert('RGB')
        assert image.getpixel((int(image.width * 0.4), int(image.height * 0.35))) == (0, 0, 0)
        assert min(image.getpixel((5, 5))) > 240


def test_failed_ocr_does_not_block_valid_vision_masks(prepared, monkeypatch):
    workspace, vision = prepared
    (workspace / 'scan.pdf').write_bytes(source_pdf('scan'))
    def broken_ocr(image):
        raise redaction.RedactionError('OCR unavailable')
    monkeypatch.setattr(redaction, '_ocr_boxes', broken_ocr)
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert result['artifact_created'] and result['redaction_regions'] == 1
    assert result['ocr_unavailable_pages'] == [1]
    assert result['warnings']
    assert not result['verified']


def test_bad_locations_still_produce_an_explicitly_incomplete_export(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / 'scan.pdf').write_bytes(source_pdf('scan'))
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(return_value=json.dumps({
        'redactions': [{'type': 'private_name', 'bbox': [0, 0, 0, 0], 'value': 'Private'}],
        'uncertain': True})))
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert result['artifact_created'] and result['partial_result']
    assert not result['redaction_applied'] and not result['verified']
    assert result['incomplete_pages'] == result['pages_without_redactions'] == [1]
    assert result['page_results'][0]['unresolved_regions'] == 1
    assert result['output_path'].exists()


def test_zero_masks_remain_explicitly_unverified(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / 'scan.pdf').write_bytes(source_pdf('scan'))
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(return_value=json.dumps({
        'redactions': [], 'uncertain': True})))
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert not result['redaction_applied'] and not result['verified']
    assert result['warnings'] and result['review_required_pages'] == [1]


def test_encrypted_pdf_requires_correct_password_and_redacts_with_it(prepared):
    workspace, vision = prepared
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(source_pdf('electronic'))).pages[0])
    writer.encrypt('test-password')
    stream = io.BytesIO()
    writer.write(stream)
    (workspace / 'locked.pdf').write_bytes(stream.getvalue())
    for password in (None, 'incorrect'):
        result = asyncio.run(redact_file(workspace, 'locked.pdf', password=password))
        assert not result['artifact_created']
        assert 'password' in result['error']
    vision.assert_not_awaited()
    result = asyncio.run(redact_file(workspace, 'locked.pdf', password='test-password'))
    assert result['artifact_created']
    assert not PdfReader(result['output_path']).is_encrypted
    assert 'test-password' not in json.dumps(result, default=str)


def test_native_page_work_finishes_before_cancellation_can_close_resources():
    import threading
    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        finished = threading.Event()
        def work():
            loop.call_soon_threadsafe(entered.set)
            release.wait(timeout=2)
            finished.set()
        task = asyncio.create_task(redaction._run_page_work(work))
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    asyncio.run(exercise())


def test_unrenderable_pdf_returns_actual_reason_without_export(prepared):
    workspace, vision = prepared
    (workspace / 'bad.pdf').write_bytes(b'not a PDF')
    result = asyncio.run(redact_file(workspace, 'bad.pdf'))
    assert not result['artifact_created']
    assert 'could not be rendered' in result['error']
    vision.assert_not_awaited()


@pytest.mark.parametrize('raw,expected', [
    ('{"redactions":[{"type":"name","bbox":[0.1,0.2,0.3,0.4],"value":"A"},'
     '{"type":"name","bbox":[0.4,0.5,', 1),
    ('{"redactions":[{"type":"name","bbox":[0.1,0.2,', 0),
    ('{"redactions":[],"uncertain":false}', 0),
    ('not json', 0),
])
def test_truncated_recovery_only_accepts_complete_objects(raw, expected):
    data = redaction._recover_truncated_detections(raw)
    assert len(data['redactions']) == expected
    assert data['uncertain'] is True


def test_second_page_truncation_preserves_all_pages_and_completed_masks(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / 'mixed.pdf').write_bytes(source_pdf('mixed'))
    complete = json.loads(DETECTION)['redactions'][0]
    partial = '{"redactions":[' + json.dumps(complete) + ',{"type":"name","bbox":[0.8,'
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(side_effect=[
        DETECTION, VisionResponseTruncated('redaction_detection_page_2', partial),
    ]))
    result = asyncio.run(redact_file(workspace, 'mixed.pdf'))
    assert result['artifact_created'] and result['redaction_regions'] == 2
    assert result['incomplete_pages'] == [2]
    assert not result['pages_without_redactions']
    assert 'vision_response_truncated' in result['page_results'][1]['issues']
    reader = PdfReader(result['output_path'])
    assert len(reader.pages) == 2
    # The warning is appended to the incomplete page, leaving source content in place.
    assert float(reader.pages[1].mediabox.height) > float(reader.pages[0].mediabox.height)
    for page in reader.pages:
        assert not page.extract_text().strip()
        image = page.images[0].image.convert('RGB')
        assert image.getpixel((int(image.width * .4), int(image.width * .35))) == (0, 0, 0)
    last_image = reader.pages[1].images[0].image.convert('RGB')
    assert last_image.getpixel((last_image.width - 2, last_image.height - 2)) == (255, 235, 165)


@pytest.mark.parametrize('failure', [RuntimeError('Provider unavailable'),
                                   redaction.RedactionError('Bad model JSON')])
def test_detection_failure_returns_marked_review_copy_even_without_masks(prepared, monkeypatch, failure):
    workspace, _ = prepared
    (workspace / 'scan.pdf').write_bytes(source_pdf('scan'))
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(side_effect=failure))
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert result['artifact_created']
    assert result['partial_result'] and not result['verified']
    assert not result['redaction_applied']
    assert result['pages_without_redactions'] == [1]
    assert result['output_path'].exists()


def test_ocr_identifiers_still_redacted_when_vision_fails(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / 'scan.pdf').write_bytes(positioned_text_pdf(("test@example.invalid", 32, 150)))
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(side_effect=RuntimeError('Provider unavailable')))
    monkeypatch.setattr(redaction, '_native_words', lambda *args: [])
    words = [{'text': 'test@example.invalid', 'left': 96, 'top': 115, 'width': 360, 'height': 39, 'line': (1,1,1)}]
    monkeypatch.setattr(redaction, '_ocr_boxes', lambda image: (words, 'test@example.invalid'))
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert result['artifact_created'] and result['redaction_regions'] == 1
    assert result['partial_result'] and not result['pages_without_redactions']


def test_complete_masks_survive_alongside_an_unlocatable_detection(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / 'scan.pdf').write_bytes(source_pdf('scan'))
    data = json.loads(DETECTION)
    data['redactions'].append({'type':'name', 'value':'Unknown', 'bbox':[0,0,0,0]})
    monkeypatch.setattr(redaction, 'ask_vision', AsyncMock(return_value=json.dumps(data)))
    result = asyncio.run(redact_file(workspace, 'scan.pdf'))
    assert result['artifact_created'] and result['redaction_regions'] == 1
    assert result['page_results'][0]['unresolved_regions'] == 1
    assert result['partial_result']


def test_visual_mask_uses_nearby_occurrence_and_preserves_other_occurrence():
    image = Image.new("RGB", (400, 400), "white")
    words = [
        {"text": "Alex", "left": 20, "top": y, "width": 22, "height": 14, "line": (1, 1, line)}
        for line, y in ((1, 40), (2, 300))
    ]
    match = redaction.Region("private_name", (0.04, 0.74, 0.11, 0.79), "Alex")
    with redaction._apply_regions(image, [match], ocr_words=words) as output:
        assert output.getpixel((30, 307)) == (0, 0, 0)
        assert output.getpixel((30, 47)) == (255, 255, 255)


def test_second_visual_pass_covers_missed_data_and_maps_crop_coordinates(prepared, monkeypatch):
    workspace, _ = prepared
    (workspace / "scan.pdf").write_bytes(positioned_text_pdf(("Synthetic handwriting", 47, 48)))
    no_findings = '{"redactions":[],"uncertain":false}'
    monkeypatch.setenv("REDACTION_REVIEW_CROPS", "true")
    monkeypatch.setattr(redaction, "_review_visible_regions", ACTUAL_VISUAL_REVIEW)
    monkeypatch.setattr(redaction, "ask_vision", AsyncMock(side_effect=[
        no_findings, no_findings,
        json.dumps({"redactions": [{"type": "private_name", "bbox": [.2, .47, .55, .65],
                                    "value": "Synthetic handwriting"}], "uncertain": False}),
    ]))
    result = asyncio.run(redact_file(workspace, "scan.pdf"))
    assert result["page_results"][0]["additional_review_regions"] == 1
    assert result["pages_without_redactions"] == []
    with PdfReader(result["output_path"]).pages[0].images[0].image.convert("RGB") as image:
        assert image.getpixel((int(image.width * .3), int(image.height * .73))) == (0, 0, 0)
        assert image.getpixel((int(image.width * .3), int(image.height * .35))) != (0, 0, 0)


def test_vertical_document_number_preserves_its_label_when_vision_disagrees():
    exact = redaction.Region("document_number", (.95, .6, .96, .67), "TEST-2048", localized=True)
    label = redaction.Region("document number", (.94, .46, .96, .60), "Document number")
    wrong_orientation = redaction.Region("identifikator dokumenta", (.90, .57, .98, .59), "TSET-2840")
    unrelated = redaction.Region("private_name", (.10, .20, .30, .23), "Alex Example")
    kept, needs_review = redaction._reconcile_document_regions([label, wrong_orientation, unrelated], [exact])
    assert kept == [unrelated]
    assert needs_review
    image = Image.new("RGB", (400, 400), "white")
    with redaction._apply_regions(image, kept + [exact], ocr_words=[]) as output:
        assert output.getpixel((382, 250)) == (0, 0, 0)
        assert output.getpixel((382, 210)) == (255, 255, 255)


def test_handwritten_name_grounding_covers_all_words_when_ocr_omits_a_letter():
    image = Image.new("RGB", (450, 450), "white")
    words = [
        {"text": token, "left": left, "top": 100, "width": width, "height": 20, "line": (1, 1, 1)}
        for token, left, width in (("Alex", 40, 35), ("xa", 85, 20), ("mple", 110, 40))
    ]
    guessed = redaction.Region("private_name", (.18, .24, .33, .29), "Alex Example")
    with redaction._apply_regions(image, [guessed], ocr_words=words) as output:
        assert output.getpixel((42, 110)) == (0, 0, 0)
        assert output.getpixel((145, 110)) == (0, 0, 0)
        assert output.getpixel((170, 110)) == (255, 255, 255)


def positioned_text_pdf(*items):
    stream = io.BytesIO()
    canvas = Canvas(stream, pagesize=(200, 200))
    for value, x, y in items:
        canvas.setFillColorRGB(.8, 0, 0)
        canvas.drawString(x, y, value)
    canvas.showPage()
    canvas.save()
    return stream.getvalue()


def test_corner_guess_is_replaced_by_all_visible_native_text_locations(prepared, monkeypatch):
    workspace, vision = prepared
    (workspace / "source.pdf").write_bytes(positioned_text_pdf(
        ("Maja Novak", 36, 140), ("Maja Novak", 65, 50), ("JAVNO", 12, 14),
    ))
    vision.return_value = json.dumps({
        "redactions": [{"type": "name", "value": "Maja Novak", "bbox": [.001, .001, .018, .018]}],
        "uncertain": False,
    })
    result = asyncio.run(redact_file(workspace, "source.pdf"))
    assert result["redaction_regions"] == 2
    assert not result["withheld_pages"]
    with PdfReader(result["output_path"]).pages[0].images[0].image.convert("RGB") as image:
        assert image.getpixel((5, 5)) == (255, 255, 255)
        assert image.getpixel((int(image.width * .25), int(image.height * .28))) == (0, 0, 0)
        assert image.getpixel((int(image.width * .45), int(image.height * .73))) == (0, 0, 0)
        with image.crop((0, int(image.height * .88), image.width, image.height)) as footer:
            assert any(r > 140 and g < 80 and b < 80 for r, g, b in footer.getdata())


def test_unresolved_blank_corner_hides_original_page_by_default(prepared, monkeypatch):
    workspace, vision = prepared
    monkeypatch.delenv("REDACTION_UNCERTAIN_PAGE_POLICY")
    (workspace / "source.pdf").write_bytes(positioned_text_pdf(("Maja Novak", 70, 85)))
    vision.return_value = json.dumps({
        "redactions": [{"type": "name", "value": "Unknown value", "bbox": [.001, .001, .018, .018]}],
        "uncertain": False,
    })
    result = asyncio.run(redact_file(workspace, "source.pdf"))
    assert result["artifact_created"] and result["withheld_pages"] == [1]
    assert result["redaction_regions"] == 0
    assert "unconfirmed_mask_locations" in result["page_results"][0]["issues"]
    assert "V celoti skrite strani: 1." in result["message_to_user"]
    with PdfReader(result["output_path"]).pages[0].images[0].image.convert("RGB") as image:
        with image.crop((0, 0, image.width, image.width)) as original_area:
            assert original_area.getextrema() == ((0, 0), (0, 0), (0, 0))


def test_vertical_margin_value_is_redacted_at_its_actual_position(prepared):
    workspace, vision = prepared
    stream = io.BytesIO()
    canvas = Canvas(stream, pagesize=(200, 200))
    canvas.translate(185, 53)
    canvas.rotate(90)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(0, 0, "AX-985123")
    canvas.showPage()
    canvas.save()
    (workspace / "vertical.pdf").write_bytes(stream.getvalue())
    vision.return_value = json.dumps({
        "redactions": [{"type": "document_number", "value": "AX-985123", "bbox": [.01, .01, .04, .025]}],
        "uncertain": False,
    })
    result = asyncio.run(redact_file(workspace, "vertical.pdf"))
    assert not result["incomplete_pages"]
    assert result["redaction_regions"] == 1
    with PdfReader(result["output_path"]).pages[0].images[0].image.convert("RGB") as image:
        assert image.getpixel((int(image.width * .91), int(image.height * .64))) == (0, 0, 0)
        assert image.getpixel((10, 10)) == (255, 255, 255)


def test_one_visual_call_accepts_shell_workspace_aliases(prepared, monkeypatch):
    workspace, vision = prepared
    (workspace / "source.pdf").write_bytes(source_pdf("electronic"))
    review = AsyncMock(side_effect=AssertionError("Default processing ran extra visual review"))
    monkeypatch.setattr(redaction, "_review_visible_regions", review)
    result = asyncio.run(redact_file(
        workspace, "/workspace/source.pdf", output_path="/workspace/exports/output.pdf",
    ))
    assert result["artifact_created"]
    assert result["input_path"] == "/source.pdf"
    assert result["output_path"] == workspace / "exports/output.pdf"
    assert result["output_path"].is_file()
    assert vision.await_count == 1
    review.assert_not_awaited()


def test_invalid_destination_fails_without_processing(prepared):
    workspace, vision = prepared
    result = asyncio.run(redact_file(workspace, "/source.pdf", output_path="/workspace/exports/../output.pdf"))
    assert not result["artifact_created"]
    assert result["retryable"] is False
    vision.assert_not_awaited()
