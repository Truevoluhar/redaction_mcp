# MCP za redakcijo PDF

Storitev izriše strani PDF-ja, poišče osebne podatke z vizualnim modelom in OCR ter izdela kopijo za človeški pregled. Podpira obstoječi potek za skenirane, elektronske in šifrirane dokumente.

## Namestitev

1. V `redaction_mcp/.env` nastavi `REDACTION_WORKSPACE_API_URL` na osnovni naslov Workspace API, dosegljiv iz kontejnerja, npr. `http://workspace-api:8090` v skupnem omrežju. Nastavi tudi `REDACTION_BIFROST_URL` za inferenco, `REDACTION_BIFROST_KEY` in `REDACTION_BIFROST_MODEL`. Za OpenAI GPT-4.1 uporabi `REDACTION_THINKING_CONTROL=none`.
2. MCP zaženi samostojno. Za lokalni Podman lahko uporabiš spodnje ukaze. Poveži še kontejner Workspace API v isto omrežje, če do njega še nimaš interne poti.

   ```sh
   podman network create redaction-net
   podman network connect --alias bifrost redaction-net bifrost
   podman network connect --alias workspace-api redaction-net <kontejner-workspace-api>
   podman build -t localhost/redaction-mcp:pilot .
   podman run -d --name redaction-mcp --network redaction-net \
     --env-file .env localhost/redaction-mcp:pilot
   ```

3. V Bifrostu registriraj Streamable HTTP MCP na `http://redaction-mcp:8092/mcp` v skupnem omrežju. Dovoli orodje za agentov ključ, osveži odkrita orodja po posodobitvi in pusti samodejno izvajanje izklopljeno. Za drugo ime gostitelja ga vključi v `REDACTION_MCP_ALLOWED_HOSTS`.
4. V agentovem okolju nastavi `BIFROST_MCP_ENABLED=true` in dodaj točno odkrito ime orodja v `MCP_FORWARD_USER_GUID_TOOLS`, npr. `MCP_FORWARD_USER_GUID_TOOLS=redaction_mcp-redact_pdf_personal_data`. Obstoječa imena ohrani kot seznam, ločen z vejicami. Agent generično posreduje `guid` prijavljene seje orodjem s tega seznama, ki ga deklarirajo v shemi.

MCP prek obstoječega Workspace API prebere vhod in shrani rezultat pod `/exports/` prijavljenega uporabnika. Podpira klice iz `agent_v6_deep` in `anonymizer_service`. Uporabniški `guid` je sejno poverilo. Za povezave med gostitelji uporabi TLS in zaščiti oziroma izklopi beleženje argumentov klicev ter poizvedbenih parametrov v Bifrostu in na posrednikih.

Pri prehodu s stare postavitve zaženi agent z osnovnim Compose projektom. V obstoječih workspaceih lahko ostane prej kopirana veščina `/.agent/skills/redact-pdf`; pri uporabi novega orodja se lahko odstrani v posameznem workspaceu.

## Preizkus

Iz mape `redaction_mcp` namesti odvisnosti iz `requirements.txt` in `pytest` ter zaženi `python -m pytest -q tests`. Integracijski preizkus potrebuje tudi sosednji projekt `agent_v6_deep` in njegove Pythonove odvisnosti.

```sh
PYTHONPATH=../agent_v6_deep:tests python -m pytest -q integration
```

## Zaznavanje in pregled

MCP vključi vse zaznane osebne podatke, tudi imena v uradnih in poslovnih vlogah. Uporablja besedilno plast PDF-ja, OCR v štirih orientacijah ter en vizualni pregled cele strani. Z `REDACTION_REVIEW_CROPS=true` lahko za zahtevne dokumente vključiš še dva dodatna vizualna klica na stran. Privzeti `REDACTION_VISION_TIMEOUT=35` omeji trajanje posameznega vizualnega klica v sekundah. Pri najdenih besedilnih vrednostih prekritje veže na dejansko lego vidnega besedila in prekrije tudi ponovitve. Pravokotnik brez vidne vsebine zavrne. Izhodni PDF je sestavljen iz obdelanih slik in nima izvorne besedilne plasti.

Privzeto `REDACTION_UNCERTAIN_PAGE_POLICY=withhold` v celoti skrije strani z nerazrešenimi lokacijami, napakami zaznavanja ali brez prekritij. Seznam je v `withheld_pages`. Nastavitev `preview` ohrani delno obdelane strani z opozorilom samo za interni ročni pregled. Pri vseh rezultatih pred deljenjem preglej vse strani. Podatke, ki jih ne prepozna noben način zaznavanja, je še vedno mogoče spregledati.

Za modele OpenAI GPT-4.1 uporabi `REDACTION_THINKING_CONTROL=none`. Qwen uporablja `chat_template_kwargs`.
