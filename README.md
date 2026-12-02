# MCP za redakcijo PDF

Storitev izriše strani PDF-ja, poišče osebne podatke z vizualnim modelom in OCR ter izdela kopijo za človeški pregled. Podpira obstoječi potek za skenirane, elektronske in šifrirane dokumente.

## Uporabniški workspace prek Workspace API

Odjemalec `agent_v6_deep` in spletna aplikacija `anonymizer_service` zaženeta agentovo opravilo s sejo prijavljenega uporabnika. Agent pri klicu dovoljenega MCP-orodja doda trenutni `guid` na strežniški strani. Redakcijski MCP ga uporabi za prenos PDF-ja in shranjevanje kopije v uporabnikov `/exports/` prek obstoječega Workspace API.

- V okolje `redaction-mcp` dodaj `REDACTION_WORKSPACE_API_URL`, npr. `http://workspace-api:8090`, če sta kontejnerja v istem omrežju.
- V agentovem okolju lahko z `MCP_FORWARD_USER_GUID_TOOLS` nastaviš seznam točnih imen zaupanja vrednih orodij, ločenih z vejico. Privzeti imeni za redakcijo sta `redact_pdf_personal_data` in `redaction_mcp-redact_pdf_personal_data`. Dodatno orodje mora imeti v MCP shemi argument `guid`. Agent ga odstrani iz sheme za model in doda ob dejanskem klicu prek Bifrosta. Prazna nastavitev posredovanje izključi.
- V Bifrostu omogoči orodje za agentov ključ in pusti samodejno izvajanje izklopljeno. Po posodobitvi MCP osveži odkrita orodja, da bo Bifrost videl novo shemo.
- `guid` je uporabnikovo sejno poverilo. Bifrost in dovoljena orodja ga prejmejo, zato uporabi TLS med gostitelji in zaščiti oziroma izklopi beleženje argumentov klicev ter poizvedbenih parametrov.
- Posodobi `agent-api` in `redaction-mcp`. Pri samostojnem zagonu Podmana uporabi spodnje korake za omrežje in izpusti ustvarjanje ter priklop volumna.

## Poskusna namestitev na Linuxu s Podmanom in skupnim volumnom

Uporabi isti uporabniški račun in način Podmana, s katerim sta zagnana `agent-api` in Bifrost. Postopek predpostavlja, da oba tečeta na istem Linux gostitelju ter da je kontejner Bifrosta v načinu bridge in posluša na portu 8080.

V mapi `redaction_mcp` kopiraj `.env.example` v `.env` in omeji dostop do datoteke z `chmod 600 .env`. Za prvi preizkus z nastavitvami iz uspešnega lokalnega testa uporabi naslednje vrednosti.

```dotenv
REDACTION_BIFROST_URL=http://bifrost:8080/openai
REDACTION_BIFROST_KEY=<virtualni-ključ-za-model>
REDACTION_BIFROST_MODEL=openai/gpt-4.1
REDACTION_THINKING_CONTROL=none
```

Za interni vizualni Qwen podaj njegov točen alias in nastavi `REDACTION_THINKING_CONTROL=chat_template_kwargs`.

```sh
podman network create redaction-net
podman network connect --alias bifrost redaction-net bifrost
podman volume create redaction-transfer
podman build -t localhost/redaction-mcp:pilot .
podman run -d --name redaction-mcp --network redaction-net \
  --env-file .env \
  -v redaction-transfer:/var/spool/redaction:z \
  localhost/redaction-mcp:pilot
```

Zadnji `bifrost` v ukazu `network connect` je ime obstoječega kontejnerja. V Bifrostu registriraj Streamable HTTP MCP na `http://redaction-mcp:8092/mcp` in dovoli `redact_pdf_personal_data` za agentov `BIFROST_MCP_API_KEY`. Auto-execute lahko ostane izklopljen. [Podmanove omrežne povezave](https://docs.podman.io/en/latest/markdown/podman-network-connect.1.html) · [Registracija v Bifrostu](https://docs.getbifrost.ai/mcp/connecting-to-servers)

Če je Bifrost zagnan z `--network=host`, lahko MCP prav tako zaženeš v načinu host. V `.env` uporabi `REDACTION_BIFROST_URL=http://127.0.0.1:8080/openai`, v ukazu `podman run` pa uporabi `--network host -e REDACTION_MCP_HOST=127.0.0.1`. V Bifrost vpiši `http://127.0.0.1:8092/mcp`.

Če je Bifrost na drugem strežniku, v `.env` uporabi njegov obstoječi naslov za inferenco. Preskoči ukaz `podman network connect` in v `podman run` dodaj `-p <interni-IP-Linux-gostitelja>:8092:8092`. V Bifrostu registriraj `http://<interni-IP-Linux-gostitelja>:8092/mcp` ter ta IP z vrati dodaj v `REDACTION_MCP_ALLOWED_HOSTS`. Agent in redakcijski MCP sta pri tem še vedno na istem Podmanovem gostitelju zaradi skupnega volumna.

V agentovem `.env` nastavi `BIFROST_MCP_ENABLED=true` in uporabi naslov `BIFROST_MCP_URL`, ki je dosegljiv iz agentovega kontejnerja. Če agent že uporablja lokalni Bifrost, je to običajno `http://127.0.0.1:8080/mcp`. Iz mape `agent_v6_deep` posodobi agent z dodatkom za priklop skupnega volumna.

```sh
podman compose -f docker-compose.yml -f compose.redaction.yml \
  up -d --no-deps --build agent-api
```

Za preizkus naloži sintetični PDF z imenom in drobno navpično številko dokumenta. Agent mora vrniti PDF v `/exports/`. V izhodu preveri prekritje obeh vrednosti in berljivost oznake ob številki. Za diagnostiko uporabi `podman logs redaction-mcp`. Če prenos odpove, v obeh kontejnerjih preveri zapisljivost `/var/spool/redaction` in izpis `id -u`. Prenosne mape imajo pravice `0700` in zahtevajo isti preslikani UID. Oznaka `:z` omogoča souporabo volumna pri vključenem SELinuxu. [Podmanovi volumni in SELinux](https://docs.podman.io/en/latest/markdown/podman-run.1.html#volume-v-source-volume-host-dir-container-dir-options)

## Namestitev s skupnim volumnom in Docker Compose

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
