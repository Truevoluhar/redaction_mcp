# MCP za redakcijo PDF

Storitev izriše strani PDF-ja, poišče osebne podatke z vizualnim modelom in OCR ter izdela kopijo za človeški pregled. Podpira obstoječi potek za skenirane, elektronske in šifrirane dokumente.

1. V tem projektu kopiraj `.env.example` v `.env` ter nastavi Bifrostov URL za inferenco, virtualni ključ in ime vizualnega modela s podporo strukturiranemu izhodu. V mapi `redaction_mcp` zaženi storitev s svojim Compose projektom.

   ```sh
   docker compose up -d --build
   ```

2. V Bifrostu registriraj storitev kot Streamable HTTP MCP. Uporabi `http://redaction-mcp:8092/mcp`, če Bifrost deli Dockerjevo omrežje s storitvijo. Za Bifrost na gostitelju uporabi `http://127.0.0.1:8092/mcp`. Dovoli orodje `redact_pdf_personal_data` za agentov ključ. Časovna omejitev celotne poti mora dopuščati obdelavo večstranskih PDF-jev. [Navodila Bifrosta za registracijo MCP](https://docs.getbifrost.ai/mcp/connecting-to-servers)
3. V `agent_v6_deep/.env` nastavi `BIFROST_MCP_ENABLED=true`, `BIFROST_MCP_URL` na Bifrostov `/mcp` in `BIFROST_MCP_API_KEY` na ključ z dostopom do orodja. Nato iz mape `agent_v6_deep` zaženi agent z dodatkom za priklop volumna.

   ```sh
   docker compose -f docker-compose.yml -f compose.redaction.yml up -d --build agent-api
   ```

MCP-jev Compose ustvari volumen `redaction-transfer`, agentov Compose pa ga priklopi kot zunanji volumen. Oba projekta za skupni Dockerjev volumen uporabi na istem gostitelju. Če določiš drugo ime z `REDACTION_TRANSFER_VOLUME`, nastavi enako vrednost v obeh projektih. Pri ustavljanju storitev ohrani volumen, dokler ga agent še uporablja.

Agent modelu izpostavi `redact_pdf_personal_data(path, output_path?, password?)`. Za vsak klic ustvari zasebno mapo na skupnem volumnu `redaction-transfer`. Bifrost prejme naključni identifikator prenosa in izbirno geslo. PDF se prenese po volumnu. MCP na njem pripravi rezultat, agent pa ga shrani v uporabnikov `/exports/` in odstrani začasno mapo. Pri ločenem nameščanju oba procesa potrebujeta isti volumen in pravice za dostop do teh map. Vmesnik MCP naj bo dostopen Bifrostu po notranjem omrežju. Storitev pošlje slike strani konfiguriranemu vizualnemu modelu prek Bifrosta.

Nastavitev `REDACTION_MCP_ALLOWED_HOSTS` vsebuje dovoljene vrednosti glave Host. Pri drugem imenu ali vratih dodaj naslov, ki ga uporablja Bifrost. `REDACTION_MCP_BIND` določa naslov za objavo vrat na gostitelju.


## Preizkus

Iz mape `redaction_mcp` namesti odvisnosti iz `requirements.txt` in `pytest` ter zaženi `python -m pytest -q tests`. Integracijski preizkus potrebuje tudi sosednji projekt `agent_v6_deep` in njegove Pythonove odvisnosti.

```sh
PYTHONPATH=../agent_v6_deep:tests python -m pytest -q integration
```

Pri drobnih oznakah OCR pregleda stran tudi v obeh navpičnih orientacijah. Položaj ponovljenega besedila se primerja z mestom, ki ga je označil model. Pri rokopisu se ime lahko poveže z zaporednimi besedami OCR tudi ob manjši napaki prepisa. Pri neskladnem položaju navpične številke s prednostjo uporabi OCR in označi stran za pregled. Pri nizki zanesljivosti OCR, manjkajočih prekritjih ali drugih zaznanih težavah vizualni model dodatno pregleda dva prekrivajoča se izreza že prekritih strani. Rezultat je vedno kopija za človeški pregled.

Za modele OpenAI GPT-4.1 uporabi `REDACTION_THINKING_CONTROL=none`. Qwen uporablja `chat_template_kwargs`.
