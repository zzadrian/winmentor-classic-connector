# Protocolul conectorului, versiunea 1

Windows inițiază toate conexiunile. Conectorul nu deschide un port, nu expune
COM/DCOM și nu execută metode sau căi trimise de server. Acest repository conține
clientul. Endpointurile trebuie implementate separat în aplicația integratoare.

O instalare aparține unui beneficiar. Fiecare integrare are propriul token,
endpoint HTTPS, firme și operații autorizate. Serverul trebuie să lege tokenul de
aceeași combinație beneficiar/instalare/integrare, nu să se bazeze doar pe URL.
Configurația locală impune încă o verificare a firmei, lunii, operației și mapărilor.

## Cererea

Exemple complete sunt în `examples/`. Identitatea integrării provine din canalul
configurat sau din argumentul operatorului local, niciodată din corpul cererii.

```json
{
  "version": 1,
  "request_id": "delivery-20261006-001",
  "company": "testdev",
  "operation": "incoming.delivery.import",
  "year": 2026,
  "month": 10,
  "payload": {
    "number": 911001, "date": "2026-10-06", "partner": "1", "series": "",
    "receipt_number": 931001, "receipt_date": "2026-10-06",
    "lines": [{
      "article": "TST-MAT4", "unit": "T", "quantity": "0.5", "price": "50",
      "warehouse": "TST", "accounting_type": "MDEP"
    }]
  }
}
```

Versiunea 1 acceptă strict cheile documentate. Numerele financiare sunt șiruri
zecimale cu punct, fără exponent, până la 12 cifre întregi și 6 zecimale. Nu se
acceptă valori JSON float. Datele sunt ISO și trebuie să fie în luna cererii.
Textul respinge separatorii INI și caracterele de control. JSON cu chei duplicate,
NaN, câmpuri necunoscute sau peste 2 MiB este respins.

Operații disponibile:

| Operație | Payload și rezultat |
| --- | --- |
| `catalogs.read` | Parametrii de citire; articole, parteneri, gestiuni și monede, rânduri COM; din 0.1.14, numai cerute în `tables`, nomenclatorul din tabelele WinMENTOR (mai jos) |
| `catalogs.article.create` | Din 0.1.14: un articol nou (`AddProduct`), niciodată modificarea unuia existent (mai jos) |
| `stock.read` | Parametrii de citire; `GetStocArticoleExt4`; din 0.1.9, numai cerut în `tables`, și `GetStocuriPeGestiuni` (gestiune; cod gestiune; articol; cod; cont; UM; cantitate; preț; preț de înregistrare; TVA), care dă contul de stoc al fiecărui lot |
| `suppliers.balance.read` | Parametrii de citire; `GetSolduriFurn` |
| `customers.balance.read` | Parametrii de citire; `GetSolduri` |
| `incoming.read` | Parametrii de citire; `GetIntrari` |
| `customers.statement.read` | Din 0.1.19: fișa analitică a unui partener, refăcută din tabelele WinMENTOR (mai jos) |
| `incoming.delivery.import` | Document complet, selector 3, `Operatie=A` |
| `incoming.invoice.import` | Document complet, selector 1, `Operatie=A` |
| `timesheet.export` | Angajați cu marca, formație și o valoare pentru fiecare zi a lunii; XLS în rezultat |

Parametrii de citire sunt toți opționali; `{}` citește totul, ca înainte:

- `tables`: o parte din tabelele operației, de exemplu `["GetListaParteneri"]`.
- `partner_id`: `CodExtern` (implicit) sau `CodFiscal`. Importurile folosesc câmpul din
  configurația firmei (`partner_id`, implicit `CodExtern`). O firmă fără coduri externe pe parteneri are prima coloană goală cu
  `CodExtern`. Soldurile arată codul fără `RO`.
- `offset` și `limit` (cel mult 20.000): pagina din fiecare tabel. Rezultatul are
  `totals`, numărul de rânduri ale fiecărui tabel înainte de tăiere, și `offset`.
  Lista de parteneri din aplicația integratoare are peste 11.000 de rânduri și 2,2 MiB, peste
  limita unui mesaj.
- `fiscal_codes` (cel mult 2.000), numai cu `tables: ["GetListaParteneri"]`: păstrează
  partenerii cu aceste coduri fiscale, cu sau fără `RO`.
- `partner_names: true`, numai la solduri și cu `partner_id: "CodFiscal"`: adaugă
  `GetListaParteneri` cu partenerii din rândurile soldurilor, citiți în aceeași sesiune.
- `accounts: true`, numai la solduri: adaugă tabelul `SoldPart`, soldul fiecărui partener
  pe fiecare cont, la sfârșitul lunii cererii (documentele lunii incluse). DocImpServer nu
  dă contul, deci rândurile vin din tabelele Paradox ale firmei (`<lună>/SoldPart.DB`,
  `<lună>/NCONT.DB`, `NPART.DB`, `NMONEDE.DB` din `winmentor_data_dir`, implicit `DATA`
  lângă directorul DocImpServer). Un rând: cod fiscal așa cum e salvat; simbolul contului;
  moneda; sold în lei; sold în valută; denumirea partenerului. Soldul pozitiv e debitor.
- La `suppliers.balance.read`, `accounts: true` adaugă (0.1.10+) și tabelul `Obligatii`,
  documentele încă deschise la sfârșitul lunii cererii, pe fiecare cont, cele din
  scadențarele WinMENTOR („Obligații de plată”). Nu are câmp propriu, pentru compatibilitate înapoi cu aplicațiile care nu cunosc încă tabelul. `GetSolduriFurn` omite facturile la avizele furnizorilor (tip 9),
  acestea nu. Din aceleași tabele Paradox, plus `<lună>/ObligPI.DB` (facturi, bonuri, note) și
  `<lună>/ObligF.DB` (plăți încă necompensate cu o factură). Un rând: cod fiscal; simbolul
  contului; moneda; `Document` sau `Plata`; tipul numeric WinMENTOR; documentul cum îl arată
  WinMENTOR (prefix și număr, ex. `F.ABC501`); data; scadența (numai la documente); valoarea;
  restul; denumirea partenerului. Sumele sunt cum le ține WinMENTOR, pozitive; o stornare e
  minus. Rândurile cu rest sub o jumătate de ban lipsesc.

Tabelele Paradox sunt **numai citite**: fișierul original e deschis doar pentru citire, cu
partajarea implicită Windows, și citit întreg în memorie; nimic nu e scris, redenumit,
blocat, reparat sau reindexat, iar fișierele de index și de blocare nu sunt atinse. Un
fișier care se schimbă în timpul citirii e citit din nou (de cel mult trei ori). Un antet
sau un tip de câmp neașteptat opresc citirea cu `PARADOX_FORMAT_UNEXPECTED`, fără ghicire.
Din 0.1.18, un rând de sold sau de obligație al cărui partener nu există în NPART nu mai
oprește citirea. Rândul pleacă cu codul fiscal gol și cu „Partener N negasit in WinMENTOR”,
iar aplicația integratoare îl păstrează, vizibil, sau îl lasă deoparte după cont, ca pe oricare altul. Pe
23.11.2026, un extras pe 581 cu partenerul 10, care lipsea din NPART, a oprit situația
contabilă, deși 581 nu intră în ea. Un cont sau o monedă negăsite opresc în continuare citirea
cu `PARADOX_REFERENCE_MISSING`: rândul nu poate fi așezat, iar dacă l-am lăsa deoparte, am putea
ascunde un sold.

`serve` publică rezultatul imediat după fiecare job, fără să aștepte intervalul.

O citire eșuată este finală (`failed`) și nu oprește coada: nu scrie nimic în
WinMENTOR. Dacă DocImpServer pornit pentru o citire nu se închide, conectorul îl
oprește; după un import nu îl oprește niciodată.

Citirile păstrează rândurile furnizorului și numele metodei, fără a inventa o
schemă contabilă completă. În particular, `GetIntrari` și soldurile au omisiunile
documentate în probe. Un răspuns gol nu dovedește inexistența oricărui document.

Importurile acoperă subsetul probat: seria goală, moneda locală, cantități pozitive,
articole și gestiuni existente. Valuta, seriile neprobate, retururile, legăturile
la avize, încasările, plățile și REMAT sunt refuzate. Nomenclatoarele sunt numai
citite. Nu există fallback spre shell, SQL, fișiere INI arbitrare sau scriere Paradox; Paradox
se folosește numai la citirea `accounts` de mai sus.

Pontajele acceptă ore întregi de la 1 la 24, celulă goală și `Co`. Rezultatul are
BIFF8 XLS cu 44 de coloane, două antete, date de la rândul 3 și coloana 1. Zilele
lucrate se numără din prezențe, inclusiv normele sub 8 ore. `imported=false` și
avertismentele precizează importul manual, zilele active și salarizarea nevalidate.

## Stări și repetare

`queued` devine `running` într-o tranzacție sincronizată pe disc înainte de pornirea
procesului separat. Stările terminale sunt:

- `succeeded`: citire încheiată, fișier generat sau confirmare explicită a operatorului.
  Câmpul `verification` distinge aceste situații și simularea.
- `failed`: respingere înainte de import sau confirmare locală că nu s-a aplicat.
- `needs_review`: importul a răspuns, dar dovada contabilă este incompletă.
- `unknown`: proces întrerupt, timeout sau rezultat pierdut. Nu se face retry automat.

Importurile COM nu ajung automat în `succeeded`: `GetIntrari` permite compararea
parțială a liniilor, dar nu confirmă seria, tipul, NIR-ul și notele contabile.
`resolve` este o comandă locală ce cere amprenta cererii și dovada verificării.
Confirmarea păstrează explicit `verification=local_operator`.

Cheia tehnică este integrare + firmă + request_id. Același conținut întoarce aceeași
operație, iar alt conținut produce conflict. Identitatea de business include firma,
luna, operația, partenerul, seria și numărul. Un ID tehnic nou pentru același document
nu produce alt import. Sunt rezervate suplimentar numărul documentului și NIR-ul în
firmă/lună, conservator și între integrări, până la validarea regulilor de coliziune.

O înlocuire cere `revision` cu exact o unitate mai mare și `replaces` egal cu ID-ul
original al ultimei revizii. Aceasta trebuie să fie confirmată, iar configurația să
permită înlocuiri. Pachetul este complet. O operație ambiguă nu poate fi reluată cu un
ID nou. Prima revizie a unui document respins înainte de scriere (`write_attempted=false`)
poate fi retrimisă cu un ID nou; același ID întoarce răspunsul vechi. NIR-ul rămâne rezervat
documentului: alt furnizor sau alt număr cere alt NIR. Un `resolve` cu `not_applied` nu îl
repune în coadă. Nu există comandă de ștergere a istoricului sau retry forțat.

De la 0.1.11 se înlocuiește numai avizul de intrare (`incoming.delivery.import`). Confirmată
înseamnă atestată (`resolve` cu `applied`) sau scrisă și recitită ca trimisă de un proces
DocImpServer nou (`persisted_readback_matches=true`, avizele importului de noapte). Înainte de
scriere conectorul verifică, fără să scrie nimic dacă una nu ține:

- avizul există o singură dată în WinMENTOR (`DOCUMENT_NOT_FOUND`, `DOCUMENT_AMBIGUOUS`);
- are exact liniile reviziei pe care o înlocuiește, deci nu l-a corectat nimeni de mână
  (`CHANGED_IN_WINMENTOR`);
- nicio factură la aviz neanulată, din luna avizului până azi, nu are o linie cu sursa în el
  (`HAS_INVOICE`, cu facturile găsite). WinMENTOR însuși acceptă suprascrierea unui aviz
  facturat și lasă factura nepotrivită (TESTDEV, 06.11.2026), deci refuzul este al conectorului;
- schimbarea se vede la recitire (data sau liniile): una numai de observații, NIR sau tip contabil
  nu ar putea fi confirmată (`NO_OBSERVABLE_CHANGE`);
- avizul e din ultimele două luni (`REPLACEMENT_PERIOD_TOO_OLD`), ca verificarea facturilor să
  citească puține luni sub lacătul conectorului.

Se înlocuiește numai la o firmă care numește furnizorii prin cod fiscal (`partner_id=CodFiscal`):
avizul se caută în `INTRARI` după acest cod. Restricția se aplică la trimitere, așa că o revizie
salvată de o versiune anterioară rămâne lizibilă. Între verificare și scriere cineva poate pune o
factură pe aviz; după scriere conectorul verifică din nou și, dacă apare una, întoarce `unknown`
(`INVOICE_APPEARED_DURING_REPLACEMENT`) și oprește coada. Înlocuirile rulează noaptea, când
contabilitatea nu lucrează în WinMENTOR.

De la 0.1.12, `payload.group` (1–20 elemente `{number, replaces}`) numește celelalte avize ale
aceluiași tichet: același furnizor și aceeași lună, câte unul pe preț. Fiecare e verificat ca avizul
însuși (o singură dată, cu liniile reviziei `replaces`, fără factură) înainte să se scrie ceva. Dacă
unul nu ține, cererea e refuzată fără scriere, cu codul lui prefixat (`GROUP_HAS_INVOICE`,
`GROUP_CHANGED_IN_WINMENTOR` etc.) și `member` = numărul lui. Un tichet la trei prețuri care acum
are unul devine o înlocuire și două anulări: aplicația integratoare trimite grupul pe prima și pe celelalte numai
după ce prima a reușit. O revizie din grup necunoscută jurnalului refuză cererea
(`GROUP_PREVIOUS_REVISION_NOT_FOUND`). `group` pe o primă revizie este invalid.

Verificările citesc `GetIntrari` și tabelele Paradox `INTRARI`/`INTRARI1` ale lunii (numai
citire).

De la 0.1.13, `incoming.invoice.import` aduce o factură de furnizor primită prin SPV, neoperată
(`Operat=N`), cum o aducea WinMENTOR; de la 0.1.15 operată (`Operat=D`), presupunând verificarea prealabilă în
aplicația integratoare înainte s-o trimită. Rezultatul spune `operated`, cum a găsit-o recitirea (nu e o condiție). Câmpurile: `series` (`SerieDoc`) și `number` (0 când numărul are numai
litere, totul e în serie), `kind` 380 factură / 381 storno (`ClasificareSAFT`, cantități negative),
`due_date` (`Scadenta`), `reverse_charge` (`TaxareInversa=D`), iar pe linie `vat` (`Item_n_TVA`),
`notes` (observațiile liniei) și `notice`, numărul avizului (`Item_n_NrAviz`). O linie cu `notice`
face factura una la aviz (selectorul 9, fără a doua intrare în stoc). Factura e rezervată pe furnizor,
serie și număr. Înainte de scriere conectorul o caută în `INTRARI` după codul fiscal, serie și număr;
una existentă, și anulată, refuză (`EXISTING_DOCUMENT_REQUIRES_REVIEW`). Un aviz de pe factură
șters și reintrodus (în jurnalul de ștergeri `LOG1` cu același furnizor și număr, alt `CodDoc`) refuză
(`NOTICE_REENTERED`, din 0.1.16): DocImp a legat o linie de avizul șters (factură de test, 19.11.2026). După scriere o recitește de
acolo: o singură dată, neanulată, de tipul așteptat, cu toate liniile și totalurile trimise; altfel
`unknown`. Cere tabelele (`data_dir`) și `partner_id=CodFiscal` (`INVOICE_CHECK_UNAVAILABLE`). `payload.annul=true` pe o revizie ulterioară anulează avizul (`Anulat=D`): rămâne în
WinMENTOR marcat anulat, fără notă contabilă și fără stoc. O înlocuire se confirmă printr-un
proces nou: liniile noi în `GetIntrari`; o anulare, prin lipsa din `GetIntrari` și avizul marcat
anulat în `INTRARI`. Altfel rezultatul este `unknown` și coada se oprește.

Avizul de intrare este rezervat pe furnizor, serie și număr, fiindcă furnizorii își
numerotează singuri avizele. NIR-ul rămâne unic în firmă și lună. Un `rolling_months` în
configurația firmei (1–3) autorizează luna curentă și lunile dinainte, ca importul
nocturn să nu ceară o modificare de configurație în fiecare lună.

La restart, orice `running` devine `unknown` și blochează instalația. Un timeout
oprește procesul Python propriu; nu ucide DocImpServer/WinMENTOR. Deblocarea locală
cere reconcilierea operațiilor necunoscute, lipsa workerului și închiderea proceselor
furnizorului. Rețeaua continuă să raporteze starea cât timp COM este blocat.

## Endpointuri HTTPS

Prefixul este `/v1/installations/{installation}/integrations/{integration}`.
Toate apelurile sunt POST JSON, cu `Authorization: Bearer ...`. Sunt obligatorii
TLS 1.2 sau mai nou, certificat valid și hostname verificat. Nu se urmăresc
redirecționări. Proxy-urile din mediu și comenzi de configurare TLS din rețea nu sunt folosite.

`/poll` primește `{"version":1,"customer":"fictional-customer","limit":1,"connector":"0.1.6"}`
(`connector` este versiunea instalată, ca serverul să o poată afișa) și întoarce exact:

```json
{
  "version": 1, "installation": "windows-lab", "customer": "fictional-customer",
  "integration": "erp-demo", "delivery_id": "lease-1", "job": {}
}
```

`job` conține cererea completă. Când nu există lucru, `job` și `delivery_id` sunt
ambele null. Serverul poate retrimite o livrare neconfirmată. Limitarea este un job
la fiecare poll și cel mult 1.000 de operații locale în așteptare.

`/results` primește starea persistentă, identitatea, `request_id`, amprenta,
`result_version` crescător și rezultatul. Confirmarea este exact
`{"accepted":true,"request_id":"...","company":"...","result_version":2}`.
Serverul face upsert pe integrare/firmă/request_id și ignoră versiunile mai vechi.
Pierderea confirmării duce la retrimiterea rezultatului, nu la reexecutarea COM.
`queued` confirmă salvarea locală, nu finalizarea contabilă. Datele și rezultatele
nu se trimit altor integrări. Fișierul XLS este inclus ca `content_base64`, cu SHA-256.

`/rejections` primește `version`, `delivery_id` și un cod static pentru cereri
permanent nevalide/refuzate. Confirmarea este `{"accepted":true,"delivery_id":"..."}`.
Nu conține payloadul respins, parole sau mesajul brut COM. Serverul închide acea
livrare. Coada plină este temporară și nu consumă livrarea.

HTTP 401/403 dezactivează integrarea în jurnal. Joburile încă nepornite sunt refuzate;
rezultatele nu se mai transmit. După restabilirea accesului, operatorul folosește
local `resume-integration`. O operație COM deja pornită nu poate fi anulată ca o
tranzacție distribuită. Revocarea nu pretinde că o poate întoarce din drum.


## Nomenclatorul și articolele noi (0.1.14)

Pentru pagina de facturi a aplicației integratoare. `GetNomenclatorArticole` numește un articol numai prin `CodExtern`, pe care
în DEMO26 îl au 121 din 2.165 de articole, și nu dă tipul contabil. `SetIDArtField` acceptă numai `CodExtern`
și `CodIntern` (TESTDEV, 09.11.2026: `Cod`, `Denumire` și altele sunt ignorate). De aceea `catalogs.read` citește,
când sunt cerute în `tables`, direct din fișierele Paradox, numai citire, fără DocImpServer:

- `Articole`: Cod; CodExtern; denumire; UM; `S` serviciu sau `D` bun; tipul contabil al unui bun (cod IOART);
  contul unui serviciu (simbol); TVA-ul lunii (procent).
- `ArticoleFurnizori`: Cod articol; codul fiscal al furnizorului; denumirea liniei la furnizor; codul ei
  (NARTFURN, ce a reținut WinMENTOR la preluarea din SPV).
- `TipuriContabile`: cod; denumire; simbol (gol când nu e pus); cont de stoc; cont de cheltuială.
- `Conturi`: simbol; denumire; clasă.

`catalogs.article.create`: `code` (CodExtern, litere și cifre, cel mult 25), `name` (cel mult 100), `unit`
(din `NUM`), `kind` `service` sau `good`, `vat` (procent), iar `account` (simbolul contului, la serviciu) sau
`accounting_type` (simbolul tipului contabil, la bun). Înainte de scriere: codul nu există nici în tabel, nici în
`GetNomenclatorArticole`, unitatea și contul (sau tipul contabil) există. WinMENTOR primește un cont pe care nu îl
are și lasă articolul fără cont, de aceea verificarea. `AddProduct` validează și scrie într-un singur apel: după
proces, articolul e recitit din `NART` (o singură dată, denumire, UM, tip și cont). Rezultat: `succeeded` cu
`article` (Cod-ul dat de WinMENTOR), `failed` fără scriere (`ARTICLE_EXISTS`, `UNIT_NOT_FOUND`,
`ACCOUNT_NOT_FOUND`, `ACCOUNTING_TYPE_NOT_FOUND`, `DOCIMP_REJECTED` când tabelul nu are articolul), altfel
`unknown`. Același cod e o singură lucrare în jurnal.

Probe TESTDEV 09.11.2026: serviciu pe 628 și pe analiticul 6028.1, citit înapoi; cod dublat refuzat de WinMENTOR
cu 414; un bun cu tipul contabil dat prin denumire refuzat („Operation not applicable”), prin cod creat fără tip
contabil. Tipurile contabile din DEMO26 nu au simbol, deci un bun nou cere întâi simbolul pus în WinMENTOR.
O factură pe articolul nou (după `CodExtern`) s-a scris cu articolul lui.

## Fișa analitică partener (`customers.statement.read`, 0.1.19)

WinMENTOR nu are tabelă cu fișa, iar DocImpServer nu are metodă pentru ea. Conectorul o reface din tabelele lunii,
numai citite, fără DocImpServer. Luna cererii (`year`, `month`) e ultima lună a fișei.

Payload: `from_year`, `from_month` (prima lună, cel mult 120 de luni), `fiscal_code` (CUI sau CNP) și/sau `name`
(căutat doar dacă nu se găsește după cod), `account` (implicit `4111`), `currency`: `echivalent` (implicit, toate
monedele în lei, cu regularizările de curs), `lei` (numai documentele în lei) sau simbolul unei monede (`EUR`, în ea).

Rezultat, rânduri cu `;`:

- `Parteneri`: cod NPART; cod fiscal; denumire; sold inițial (SoldPart al lunii dinaintea primei; 0 dacă luna nu e
  păstrată); sold final cum îl ține WinMENTOR (SoldPart al ultimei luni). Același client ținut de două ori în NPART
  are două fișe.
- `Fisa`: cod NPART; data; tip; număr; valoare; moneda valorii; debit; credit, cu patru zecimale (WinMENTOR adună
  sumele exacte și rotunjește soldul pe care îl tipărește). În ordinea datei; într-o zi, facturile înaintea plăților,
  apoi compensările și regularizările.

De unde vine fiecare rând: facturile din `IESIRI` (tip 19 și 26 „F.”, 22 „Iv.”; avizele 20 merg pe 418, bonurile de
consum 24 nu intră; anulatele nu intră); plățile și încasările din `TREZOR1`, cu contul și suma din alocările
`TREZOR2` (un rând pe linie de plată și pe ce stinge: documente sau avans rămas; banii dați înapoi clientului sunt
credit cu minus); compensările din `COMPENS`/`COMPENS1` (partea „E” creditează `PartC`, „I” debitează `PartD`);
regularizările din `REGULAR` (`EchivValuta × Curs − SoldReg`). Verificat pe 26.11.2026 pe baze de test multi-lună: pentru
fiecare partener pe 4111, în fiecare lună 12.2025–11.2026, soldul inițial plus rândurile dă SoldPart al lunii, în lei,
în valută și în echivalentul în lei al valutei; fișele scoase de contabilă din WinMENTOR se potrivesc rând cu rând,
în afara celor schimbate în WinMENTOR după ce au fost scoase.
