# Seznam změn

## 1.5.0

- Nové: entity v Home Assistantu. Doplněk sám vytvoří zařízení **SMS modem** s entitami
  Signál, Síť, Poslední přijatá SMS a Poslední odeslaná SMS. Dá se vypnout volbou
  „Entity v Home Assistantu“.
- Nové: kredit SIM. Po vyplnění kódu pro zjištění kreditu (např. `*104*#`) přibude
  entita Kredit a tlačítko Zjistit kredit; kredit se zjišťuje po spuštění a pak
  jednou za nastavený počet hodin (výchozí 24).
- Stávající nastavení, témata MQTT i automatizace zůstávají beze změny.

## 1.4.0

- Volby v nastavení mají nové názvy podle zvyklostí doplňků Home Assistantu
  (malá písmena): `gsm_device`, `gsm_pin`, `allowed_numbers`, `mqtt_host`, `mqtt_port`,
  `mqtt_username`, `mqtt_password`, `mqtt_send_topic`, `mqtt_receive_topic`, `log_level`.
- **Stávající nastavení se po aktualizaci převede samo**, nic není třeba vyplňovat znovu.
  Doplněk při prvním spuštění uloží hodnoty pod novými názvy a staré smaže.
  Kdyby se převod nepovedl, doplněk běží dál se starými názvy a zkusí to při dalším startu.
- Volba „Režim“ (`GSM_Mode`) zmizela, nic nedělala.
- Úrovně záznamu se píší malými písmeny (`info`, `debug` …).
- Témata MQTT ani tvar zpráv se nemění, automatizace a skripty zůstávají beze změny.

## 1.3.1

- Nové: USSD kódy, například zjištění kreditu `*104*#`. Zpráva `{"ussd": "*104*#"}`
  na tématu pro odesílání kód odešle a odpověď sítě přijde na téma pro přijaté SMS
  jako zpráva od odesílatele `USSD`.

## 1.3.0

První verze v repozitáři `radimnemecek/ha-sms-gateway`. Vychází z verze 1.2.1
doplňku Helios06/sms_gateway. Témata MQTT, tvar zpráv i názvy voleb zůstávají stejné.

### Bezpečnost
- Heslo k MQTT a PIN karty SIM se už nevypisují do protokolu.
- Povolená čísla (`GSM_AUTH`) se porovnávají přesně. Dřív prošla i SMS od čísla,
  které bylo jen částí povoleného čísla, a SMS se skrytým odesílatelem.
- PIN se zadává jen tehdy, když si ho SIM vyžádá, a odmítnutý PIN se znovu nezkouší.
  Dřív se PIN posílal při každém startu, takže špatný PIN mohl po třech startech SIM zablokovat.
- Číslo příjemce se kontroluje, nejde jím modemu podstrčit jiný příkaz.
- Heslo a PIN jsou v nastavení skryté (typ „heslo“).

### Opravy
- Doplněk se už „nezasekne“: každý příkaz modemu má časový limit a chyba modemu
  nebo sítě (`+CMS ERROR`) se zapíše do protokolu, místo aby doplněk navždy čekal.
- Po výpadku nebo restartu MQTT serveru se doplněk znovu přihlásí k odběru
  (dřív po restartu Mosquitta přestal posílat SMS až do svého restartu).
- Používá se nastavený port MQTT (dřív se ignoroval).
- Neplatná zpráva na tématu pro odesílání už doplněk neshodí.
- Když modem neodpovídá, není připojený nebo se odpojí za běhu, doplněk to
  srozumitelně zapíše a skončí s chybou (dřív běžel naprázdno a vytěžoval procesor).
- Česká diakritika v odesílaných SMS se převádí na písmena bez háčků a čárek
  (dřív se část písmen ztratila a část odešla jako nesmysly). Znaky jako `[ ] { } €`
  se nahrazují podobnými.
- Přijatá SMS s uvozovkami už nemá v textu zpětná lomítka navíc.
- SMS s textem „OK“ se přijme správně.
- Hesla a texty s mezerami nebo zvláštními znaky už nerozbijí spuštění.
- Texty delší než 160 znaků se zkrátí (dřív se odeslání zaseklo).

### Ostatní
- Modem se vybírá ze seznamu sériových portů; funguje jakýkoli modem, nejen Huawei
  s jednou konkrétní cestou.
- Výchozí MQTT server je `core-mosquitto`.
- České a anglické popisy voleb, česká dokumentace, nová ikona.
- Základní obraz a knihovny mají pevné verze; odstraněny nepoužívané knihovny.
- Automatické testy se simulovaným modemem.

## 1.2.1 a starší

Viz [původní repozitář](https://github.com/Helios06/sms_gateway/blob/main/CHANGELOG.md).
