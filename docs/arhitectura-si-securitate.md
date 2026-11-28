# Arhitectură și securitate

Cerințele de mai jos provin din proiectarea inițială și probele din 2 octombrie.
Din 6 octombrie, baza Python implementează configurarea și permisiunile locale,
jurnalul de operații, workerul separat, TLS outbound, DPAPI și exportul XLS.
[Protocolul v1](protocol-v1.md) și [operarea](operare.md) descriu implementarea curentă.
Procesul pe Windows și izolarea între două firme fictive sunt probate în laborator
([operare](operare.md)); la un beneficiar nou se repetă cu firmele lui.

## Componente și responsabilități

Aplicația web solicită operații de business și afișează starea lor. Conectorul
Windows autentifică solicitantul, verifică drepturile și execută numai operațiile
permise prin adaptorul DocImpServer local. Protocolul dintre aplicații trebuie
versionat și să definească precis cererile, rezultatele și erorile.

Procesul care comunică prin rețea și procesul care apelează COM vor avea o limită
clară între ele. Un blocaj sau dialog DocImpServer trebuie să oprească operația
respectivă în mod controlat, fără să paralizeze comunicarea și raportarea stării.
Implementarea folosește un supervisor cu buclă HTTPS și un subproces Python separat
pentru fiecare operație. Mutexurile împiedică suprapunerea și supraviețuirea neobservată
a unui worker după întreruperea supervisorului.

## Beneficiar, instalare, firmă și integrare

Un beneficiar poate avea mai multe firme juridice și mai multe integrări.
Fiecare instalare Windows are propria identitate. Fiecare aplicație conectată
primește drepturi explicite asupra firmelor și operațiilor necesare.

Identificatorul firmei trimis într-o cerere este doar o selecție. Conectorul trebuie
să verifice că identitatea autentificată are acces la acea firmă. Maparea către
firma WinMENTOR provine din configurația autorizată a instalării. Cererea nu poate
furniza liber o cale de disc sau modifica această mapare.

Pentru beneficiari diferiți, punctul de plecare propus este instalarea separată,
preferabil pe PC-uri sau mașini virtuale distincte când se cere o barieră puternică.
Directoarele sau procesele separate pe același Windows nu oferă protecție împotriva
compromiterii contului administrator sau a sistemului de operare. Coexistența pe
același PC trebuie evaluată explicit, inclusiv restricțiile licenței și ale COM.

Pentru fiecare firmă se separă credențialele și permisiunile, evidența operațiilor,
fișierele temporare, jurnalele, configurația și mecanismul de evitare a dublurilor.
Se verifică izolarea inclusiv la reluări după restart și la schimbarea firmei.
Aceste reguli urmează [recomandările OWASP pentru izolarea beneficiarilor](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html).

## Rețea și acces local

- Propunerea inițială este o conexiune HTTPS inițiată din Windows spre serviciul
  autorizat, cu verificarea certificatului și identități distincte pe instalare.
  DocImpServer/DCOM nu se expune direct pe internet.
- Operațiile sunt definite explicit, de exemplu consultarea stocului sau importul
  unui tip de document. Interfața nu acceptă comenzi shell, cod arbitrar sau SQL.
- Procesul de lucru primește numai drepturile Windows necesare. Instalarea sau
  actualizarea pot avea o etapă privilegiată separată. Nu presupunem rularea
  permanentă ca administrator/LocalSystem; [Microsoft documentează privilegiile
  extinse ale LocalSystem](https://learn.microsoft.com/en-us/windows/win32/services/localsystem-account).
- Secretele se păstrează într-un mecanism Windows protejat, ales împreună cu
  identitatea procesului. Trebuie să poată fi revocate și înlocuite separat pentru
  fiecare instalare, fără publicarea lor în jurnale sau în Git.
- Pachetele de actualizare trebuie autentificate, cu verificarea integrității și
  posibilitatea revenirii la versiunea anterioară a aplicației. Acest lucru nu
  implică restaurarea automată a datelor contabile.

## Execuția operațiilor

Firma și luna de lucru sunt context explicit al fiecărei operații. Până la
validarea izolării reale a sesiunilor DocImpServer, operațiile care împart aceeași
sesiune COM trebuie executate serial. Alegerea firmei, alegerea lunii și operația
propriu-zisă nu se intercalează cu o cerere pentru altă firmă.

Cererea primește un identificator unic în contextul firmei și integrării.
Reprimirea ei nu trebuie să creeze automat un document nou. Lipsa răspunsului sau
expirarea timpului de așteptare nu dovedesc că WinMENTOR nu a executat operația:
rezultatul rămâne neconfirmat până la reconciliere. Succesul necesită o confirmare
verificabilă din WinMENTOR. Jurnalul păstrează cine a cerut operația, pentru ce
firmă, starea și referința rezultatului, evitând secretele și datele inutile.

Probele extinse impun controalele de mai jos. Baza le aplică prin validări, jurnal
și refuzul capabilităților care nu au reconciliere suficientă:

- Încasările și plățile se dublează la repetarea pachetului. Starea „în execuție”
  se persistă înainte de COM; lipsa răspunsului produce „rezultat necunoscut”,
  fără retry automat. O cheie reutilizată cu alt conținut se respinge.
- Capabilitățile se activează pe versiune și configurație de firmă. BA direct
  COM și plățile fără reconciliere contabilă rămân dezactivate. API-ul nu permite
  ocolirea acestei politici printr-un nume de metodă COM primit din rețea.
- Moneda se rezolvă în nomenclator înainte de import. O valoare necunoscută se
  respinge; DocImp a acceptat o asemenea valoare și a importat în lei/curs 1.
- Factura la aviz păstrează prețul documentului sursă. Schimbarea prețului este
  blocată, fiindcă proba a lăsat valori diferite în document și jurnal.
- O citire care omite anumite tipuri de documente nu poate decide „nu există”.
  Reconcilierea folosește metode cu domeniu cunoscut sau raportează că rezultatul
  nu poate fi confirmat. Produsul nu citește baze active ca presupusă reparație.
- Filtrele COM, identificatorii, firma și luna se stabilesc explicit pentru
  operația curentă. Eșecul selectării contextului oprește execuția înainte de
  import; proba cu firmă inexistentă nu înlocuiește testul între două firme reale.

## Exemplu de configurare multi-integrare

Fiecare integrare va configura firmele autorizate, operațiile permise, mapările
de articole/parteneri, gestiunile, seriile de documente și regulile necesare fluxului
respectiv. Configurația este validată și versionată. Obiectivul este reutilizarea
aceluiași produs fără copierea codului pentru fiecare client.

## De demonstrat înaintea utilizării reale

- Pentru încasări/plăți, o cerere repetată sau primită simultan produce cel mult
  un apel de import. Dacă răspunsul COM se pierde după înregistrare, inclusiv la
  restart, operația rămâne în reconciliere și nu este reimportată automat.
  Testele trebuie să acopere și reluarea cererii cu alt identificator tehnic pentru
  aceeași încasare/plată; un identificator nou nu autorizează automat o dublură.
- Cererile unei integrări nu pot accesa alt beneficiar sau o firmă neautorizată,
  inclusiv prin modificarea identificatorilor, la reluări sau în cereri simultane.
- Blocarea DocImpServer, întreruperea conexiunii și restartul în timpul unui import
  nu produc succes fals, pierderea evidenței sau reimport necontrolat.
- Revocarea accesului, protecția secretelor și autenticitatea actualizărilor sunt
  verificate, inclusiv în scenarii de eroare.
- Modelul de rulare Windows și accesul la cheia de licențiere funcționează în
  condițiile acceptate de furnizor. Nu presupunem că DocImpServer poate rula ca
  serviciu fără sesiune interactivă; rularea în sesiunea 0 ca sarcină S4U este probată,
  inclusiv confirmarea dialogului 217 invizibil.

Protocolul v1 folosește polling HTTPS cu token separat pe integrare și rezultate
versionate. Actualizarea inițială este manuală, cu wheel verificat și director de
versiune separat. Contul Windows și amplasarea beneficiarilor se aleg la instalare.
Nu există auto-update sau izolare demonstrată față de administratorul sistemului.
