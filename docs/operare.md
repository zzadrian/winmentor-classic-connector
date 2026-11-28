# Instalare și operare

Versiunea inițială este destinată probelor supravegheate. Nu este instalată ca
serviciu pe calculatoarele beneficiarilor. WinMENTOR, licența și configurația BDE
rămân responsabilitatea instalării existente.

## Instalare locală pentru dezvoltare

Python 3.12 sau mai nou. Dependențele sunt în `pyproject.toml` și `uv.lock`. CI verifică lockfile-ul și
folosește inclusiv uneltele de build din el. Acțiunile GitHub sunt fixate la SHA-uri.

```bash
uv sync --locked --extra dev --no-install-project
uv pip install --offline --no-deps --no-build-isolation -e .
uv run --no-sync pytest
uv run --no-sync ruff check .
uv run --no-sync python -m build --no-isolation
```

Exemplul mock nu contactează rețeaua și nu importă COM. Copiază configurația și
alege un director absolut, privat, pentru starea probei. Apoi:

```bash
winmentor-connector --config config.json check-config
winmentor-connector --config config.json init
winmentor-connector --config config.json submit --integration erp-demo examples/incoming-delivery.json
winmentor-connector --config config.json work-once
winmentor-connector --config config.json status
winmentor-connector --config config.json show --integration erp-demo --company testdev demo-aviz-1 --include-result
```

`init` creează exclusiv jurnalul SQLite al conectorului. Nu migrează o bază de
business sau WinMENTOR. Nu există upgrade automat de schemă. Dacă fișierul jurnalului
dispare după inițializare, conectorul refuză recrearea lui peste istoricul pierdut.
Nu șterge jurnalul sau markerul pentru a relua o operație.

## Instalare Windows

1. Folosește un cont Windows dedicat beneficiarului și drepturi limitate. Păstrează
   conectorul, configurația și state_dir în directoare accesibile doar acelui cont.
   Nu folosi un cont comun mai multor beneficiari ca barieră de securitate.
2. Instalează wheel-ul verificat într-un mediu Python separat. `scripts/install.ps1`
   cere calea Python, wheel-ul, SHA-256 primit pe canalul de livrare de încredere și
   un director nou de versiune. Nu pornește servicii și nu schimbă WinMENTOR.
   Dependențele declarate se descarcă prin pip; nu este un kit offline complet.
3. Copiază `examples/config.windows.json` în afara repository-ului. Completează
   operatorul, directorul și firmele/lunile permise. Exemplul permite numai citiri
   și export XLS. SHA-256 fixează executabilul DocImpServer din proba 26.071/3.
   Preflight verifică și înregistrarea COM spre același executabil, în vederea
   de registru pe 32 de biți folosită de Classic BDE. Activarea COM cere explicit
   serverul local pe 32 de biți, inclusiv din Python x64.
4. Rulează `init`, apoi `secret-set testdev-password` din contul care va executa
   conectorul. Parola se cere fără afișare. Nu o pune în linia de comandă sau JSON.
5. Închide DocImpServer normal; WinMENTOR poate rămâne deschis. Rulează `doctor`,
   apoi cererea de citire cu `submit` și `work-once`. Un DocImpServer deja activ este
   refuzat, ca să nu fie reutilizată o sesiune cu context sau filtre necunoscute.

Classic BDE trebuie configurat să poată scrie în directorul de blocare `NET DIR`
și în directoarele temporare ale instalării, din contul cu drepturi limitate.
În laborator, `NET DIR` a fost mutat din `C:\` în `C:\WinMENT-Dev\NET` prin
BDE Administrator, cu toate aplicațiile BDE închise și configurația salvată înainte.
Nu acorda drepturi de scriere pe `C:\` sau `System32` pentru această cerință.

Workerul pornește executabilul verificat cu `-Embedding` și directorul de lucru
WinMENTOR, înainte de activarea COM. Pornirea implicită prin Windows SCM folosea
`System32`, unde unele citiri încercau să creeze tabele temporare BDE. Workerul
așteaptă inițializarea și, după eliberarea COM, închiderea normală a procesului
pornit de el. Un blocaj sau o ieșire anormală lasă rezultatul necunoscut, pentru
reconciliere; conectorul nu ucide procesul furnizorului.

DocImpServer 26.071 afișează după fiecare import „Runtime error 217 at …” la
închidere (`EInvalidPointer` în finalizarea proprie). Importul este deja salvat.
Dacă rezultatul a fost stabilit cu COM activ, workerul apasă OK numai pe acest
dialog al procesului pornit de el și cere codul de ieșire 216/217 corespunzător;
rezultatul primește `vendor_shutdown`. Orice alt dialog, cod sau întârziere rămâne
`unknown`.

DocImpServer scrie importul definitiv abia la închiderea procesului. Un proces oprit
forțat pierde documentul, deși propria sesiune îl putea reciti (probat 7 oct.).
De aceea un import devine `needs_review` numai după ce un DocImpServer nou îl
regăsește; altfel jobul este `unknown`, cod `PERSISTENCE_NOT_CONFIRMED`.

Din 0.1.17, o sesiune de recitire care cade (server încă deschis, eroare de pornire,
de sesiune sau de închidere) se reia de încă două ori, la 5 s, fiecare într-un DocImpServer
nou; recitirea nu scrie nimic, iar serverul ei rămas pe dialog se oprește, ca după o citire.
Un login sau o firmă refuzată nu se reiau. Înaintea oricărei sesiuni, și înainte ca o citire
căzută să pună carantina, conectorul așteaptă până la 15 s să dispară un DocImpServer care
tocmai s-a închis, apoi refuză (`VENDOR_ALREADY_RUNNING`). O reluare pornește numai dacă
se poate termina înainte de `timeout_seconds`; altfel rezultatul notează `NO_TIME_TO_RETRY`.
Motivul fiecărei încercări căzute rămâne în rezultat (`readback_failures`, vizibil cu
`show --include-result`). O recitire reușită care nu găsește avizul nu se reia: rămâne
`unknown`. Pe 23.11.2026 avizul un aviz de test a intrat în WinMENTOR, dar recitirea a
căzut după ~4 s, cât Windows încă raporta închiderea serverului care importase; o citire
ulterioară l-a confirmat. Pentru reluări, `timeout_seconds` este 180 (exemplul Windows și
configurația de pe PC).

Sarcina poate rula fără utilizator logat: `register-interactive-task.ps1 -WithoutLogon`
pornește `serve` la boot, în sesiunea 0 (S4U, fără parolă stocată). Acolo dialogul 217
este invizibil și apare după până la ~10 s; workerul îl confirmă la fel. Secretele
DPAPI create de același cont funcționează și în acest mod.

Dacă procesul conectorului cade în timpul unui import, DocImpServer rămâne orfan.
După ~6 minute COM îl închide și apare dialogul 217; OK salvează importul. În modul
interactiv operatorul apasă OK. În sesiunea 0 dialogul nu poate fi atins din altă
sesiune, iar oprirea procesului (sau restartul PC-ului) pierde importul. În ambele
cazuri conectorul repornit pune jobul `unknown` și blochează coada; după recitire,
`resolve` îl marchează `applied` sau `not_applied`. Documentul `not_applied` nu se
retrimite automat; se introduce manual în WinMENTOR.

În modul Windows, secretele și payloadurile/rezultatele jurnalului sunt protejate
cu DPAPI pentru contul curent. Directorul de stare primește ACL fără moștenire,
cu acces pentru contul curent. Metadatele de rutare rămân în SQLite. DPAPI și ACL-urile
nu protejează împotriva administratorului sau compromiterii contului respectiv.

O instalare folosește un singur jurnal. Identitatea beneficiarului/instalării și
mapările către directoarele firmelor sunt legate de acesta și nu pot fi schimbate
în tăcere. Mutexurile Windows serializează supervisorul și workerul pe calculator,
chiar între configurații diferite. În testele Linux se folosesc lockuri pe fișiere.
Izolarea COM între două firme fictive (citiri și importuri) este probată pe 7 octombrie;
la un beneficiar nou se repetă cu firmele lui înainte de activarea scrierilor.

## Note practice de instalare pe Windows (DCOM și cont dedicat)

Ce a cerut PC-ul real, în plus față de laborator:

- Contul dedicat (`wmconnector`, utilizator standard, ascuns la logare) are nevoie de
  dreptul „Log on as a batch job”; pe acel PC îl aveau numai administratorii.
- Windows refuză înregistrarea unei sarcini S4U dintr-o sesiune SSH, inclusiv pentru
  administrator, iar o sesiune SSH cu cheie nu poate folosi DPAPI. Sarcinile rulează
  deci cu parola contului, păstrată de Task Scheduler; copia este în un manager de parole.
- DCOM: implicit numai administratorii, utilizatorul interactiv și SYSTEM pot porni
  DocImpServer (evenimentul 10016). Un AppID pe CLSID-ul DocImpServer păstrează aceste
  drepturi și adaugă contul conectorului. Anulare: valoarea `AppID` din CLSID (32 de biți)
  și cheia `AppID\{9FCBA6AD-…}`.
- `winmentor_dir` este directorul executabilului, aici `D:\WinMENT\DocImpServer`.
- Numele utilizatorului WinMENTOR ține cont de litere mari și mici (`Operator`, nu `operator`).
  `LogOn` întoarce 0 la un nume greșit, iar DocImpServer întoarce totuși date; de aceea
  conectorul cere `LogOn == 1`.

### Comportament verificat la scriere cu `CodFiscal`

Pe o copie de test cu furnizori identificați prin `CodFiscal`:

- **Furnizorul:** partenerii n-au `CodExtern`. Cu `SetIDPartField("CodFiscal")`, DocImp caută
  textul exact al codului fiscal, iar firma îl are scris când cu `RO`, când fără (`10000002`,
  `RO10000001`). De aceea firma se configurează cu `"partner_id": "CodFiscal"`, iar conectorul ia
  din `GetListaParteneri` forma salvată a codului primit. Dacă nu există sau apare de două ori,
  avizul e refuzat înainte de scriere (`PARTNER_NOT_FOUND`, `PARTNER_AMBIGUOUS`).
  `partner_id` se leagă de jurnal la prima deschidere: o schimbare ulterioară oprește conectorul
  (`JOURNAL_BINDING_MISMATCH`), ca un aviz deja primit să nu fie citit ca alt furnizor.
  Un jurnal de dinainte de 0.1.7 cu avize încă în coadă păstrează `CodExtern`, singurul câmp de
  atunci; fără nimic în coadă, ia valoarea din configurație.
- **NIR:** obligatoriu (erorile 225 și 227 fără el). WinMENTOR nu refuză un NIR deja folosit:
  aplicația trebuie să dea numere unice.
- **Tipul contabil:** `NESTABILIT` nu există. Fără `Item_n_TipContabil`, validarea trece și
  recepția ia contul articolului (`3713`). `accounting_types` e opțional; o linie fără tip
  contabil e permisă.
- **Același număr la doi furnizori:** avizul 990001 a intrat la ambii. Al treilea aviz (990003),
  cu NIR-ul 990001 refolosit, a intrat și el.
- Cele trei avize au fost recitite dintr-un proces nou (`GetIntrari`, `GetReceptii`). Au rămas în
  `TESTDEV`, cu observația „PROBA CONECTOR - DOCUMENT FICTIV”.

## Conectare la o aplicație

Adaugă în integrarea configurată `endpoint`, de forma `https://connector.example.ro`,
și `token_secret`, numele secretului salvat cu `secret-set`. Endpointul nu include
cale, parolă, query sau fragment. Serverul trebuie să implementeze
[protocolul v1](protocol-v1.md). `sync-once` probează schimbul; `serve` menține
sincronizarea și workerul separat, cu reîncărcarea configurației înaintea fiecărui job.

Configurația mock refuză endpointuri externe. Aceasta împiedică folosirea accidentală
a rezultatelor simulate ca răspunsuri ale unei instalări reale.

## Întreruperi și reconciliere

`unknown` nu înseamnă import eșuat. Verifică documentul, liniile, stocul, soldul și
notele relevante prin WinMENTOR. Păstrează referința dovezii și amprenta din `show`.

```text
winmentor-connector --config config.json resolve --integration erp-demo --company testdev demo-aviz-1 --fingerprint AMPRENTA --decision applied --evidence "Referinta verificarii locale"
```

Folosește `not_applied` numai după confirmarea absenței operației. Nici această
decizie nu reintroduce automat cererea în coadă. După închiderea normală a programelor
furnizorului și rezolvarea tuturor rezultatelor necunoscute:

```text
winmentor-connector --config config.json clear-quarantine --confirm-provider-closed
```

Un rezultat `needs_review` cere aceeași confirmare contabilă; o potrivire a liniilor
nu îl transformă automat în succes. Pentru revocare, restabilește mai întâi tokenul
și drepturile serverului, apoi folosește `resume-integration INTEGRARE --confirm-access-restored`.

## Pornire și actualizare

`serve` gestionează SIGINT/SIGTERM și așteaptă termenul operației aflate în lucru.
Nu ucide programele furnizorului. Jurnalele stdout conțin ID-uri, stări și coduri,
nu payloaduri sau mesaje COM brute. `show --include-result` este pentru operatorul
local și poate afișa datele firmei; nu copia ieșirea în tichete publice.

După proba Windows, helperul `register-interactive-task.ps1` înregistrează o sarcină
cu drepturi limitate, fără să o pornească: implicit la logon, în sesiunea interactivă,
sau cu `-WithoutLogon` la boot, în sesiunea 0 (S4U), mod probat pe 7 octombrie.
Rularea ca serviciu Windows nu este validată. Nu se instalează LocalSystem și nu se
configurează DCOM la distanță.

Actualizările se pregătesc într-un director nou, dintr-un wheel cu amprentă verificată.
Oprește conectorul normal, verifică lipsa unei operații running și schimbă executabilul
configurat numai după probe. Păstrează aceeași stare și configurație. Revenirea
schimbă codul, nu restaurează date contabile sau o versiune veche a jurnalului.
Nu există auto-update sau migrare automată în această versiune.

## Probe Windows înainte de activare

În laboratorul TESTDEV din 6 octombrie 2026 au trecut instalarea din wheel,
DPAPI/ACL, protecția cererilor și rezultatelor din jurnal, workerul, citirile COM
și exportul XLS. Metadatele jurnalului rămân necriptate. Importul unui aviz cu
0.1.2 a fost urmat de eroarea nativă 217 la închiderea DocImpServer.
Conectorul a păstrat `unknown` și blocarea; reconcilierea copiei reci a confirmat
documentul, NIR-ul, stocul și nota 3711=408. Cu 0.1.3, retrimiterile cu același ID
și cu un ID nou nu au executat alt import. Nu s-a efectuat o scriere nouă cu 0.1.3.
Configurația finală permite doar citiri și export XLS, fără endpoint sau task
permanent.

Pe 7 octombrie 2026, versiunea 0.1.4 a importat patru avize fictive (911013–911016).
De fiecare dată a confirmat dialogul 217, a păstrat rezultatul și nu a pus coada în
carantină. Eroarea apare și cu toate câmpurile liniei completate și cu drepturi de
administrator, deci ține de executabilul furnizorului. Cu WinMENTOR deschis pe lista
de avize, citirea, importul și recitirea au trecut fără blocări, iar focusul a rămas
la operator. Lista deschisă arată documentul nou numai după redeschidere.

Tot pe 7 octombrie, cu 0.1.5: import în sesiunea 0 (911019); întrerupere după import
și recuperare prin OK pe dialogul orfan (911020); două firme, TESTDEV și TESTDEV2
(goală), cu citiri alternate fără scurgeri de date, import numai în TESTDEV (911021)
și refuz FORBIDDEN pentru firma sau operația neautorizată; HTTPS cu certificat
TLS/VPN real către un backend de test: poll, rezultate, respingere, verificarea
numelui de host, revocare și `resume-integration`. După crearea nomenclatoarelor în
TESTDEV2 (MDEP din interfață, apoi `AdaugaGestiune`, `AdaugaPartener`, `AddProduct`),
avizul 911030 a intrat numai în TESTDEV2. Același număr a fost importat separat și în
TESTDEV, iar retrimiterea în TESTDEV2 cu alt ID nu a creat al doilea document.
Înaintea activării scrierilor rămân verificările de mai jos.

- Round-trip DPAPI, ACL-uri și pornirea workerului din wheel instalat.
- Citiri COM în TESTDEV, verificarea firmei/lunii și închiderea fără dialog blocant (probat).
- Două firme fictive cu date distincte, alternare de context și concurență (probat).
- Întrerupere supravegheată și restart, apoi reconciliere fără import repetat (probat).
- TLS și revocare cu backendul real, folosind identități separate (probat cu backend de test).
- Reconcilierea documentului, NIR-ului și jurnalului contabil pentru fiecare flux activat.

Testele automate folosesc directoare temporare și date fictive. Nicio probă automată
nu contactează o instalare reală WinMENTOR sau baza aplicației aplicația integratoare.
