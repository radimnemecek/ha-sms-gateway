# SMS Gateway

Doplněk posílá a přijímá SMS přes USB GSM modem. S Home Assistantem komunikuje přes MQTT:

- zprávu poslanou na téma `send_sms` odešle jako SMS,
- každou přijatou SMS od povoleného čísla zveřejní na tématu `sms_received`.

Je záměrně jednoduchý a nenáročný, aby běžel na stejném zařízení jako Home Assistant
(např. Raspberry Pi 4).

## Co je potřeba

- USB GSM modem se SIM kartou (vyzkoušeno původním autorem s Huawei E3131),
- doplněk **Mosquitto broker** a integrace **MQTT** v Home Assistantu,
- uživatel pro MQTT (např. běžný uživatel Home Assistantu vytvořený jen pro tento účel).

## Nastavení

| Volba | Význam |
|---|---|
| **Modem (sériový port)** `gsm_device` | Port modemu. Vyber cestu začínající `/dev/serial/by-id/…` – nezmění se po připojení dalšího zařízení. Modem obvykle nabízí několik portů; když v protokolu uvidíš „The modem does not answer“, zkus jiný. U nové instalace je tahle volba schovaná pod přepínačem **Zobrazit nepoužité volitelné možnosti konfigurace**. |
| **PIN karty SIM** `gsm_pin` | Nech prázdné, pokud SIM PIN nevyžaduje. |
| **Povolená čísla** `allowed_numbers` | Čísla oddělená čárkou v mezinárodním tvaru, např. `+420123456789,+420987654321`. SMS od jiných čísel se zahodí (v protokolu je o tom záznam). Prázdné = nepřijímá se nic. |
| **MQTT server / port** `mqtt_host`, `mqtt_port` | S doplňkem Mosquitto nech `core-mosquitto` a `1883`. |
| **MQTT uživatel / heslo** `mqtt_username`, `mqtt_password` | Přihlášení k MQTT serveru. |
| **Téma pro odesílání** `mqtt_send_topic` | Výchozí `send_sms`. |
| **Téma pro přijaté SMS** `mqtt_receive_topic` | Výchozí `sms_received`. |
| **Podrobnost záznamu** `log_level` | Běžně `info`; `debug` vypisuje i komunikaci s modemem. |
| **Entity v Home Assistantu** `entities` | Zapnuto = doplněk vytvoří zařízení „SMS modem“ s entitami (viz níže). |
| **Kód pro zjištění kreditu** `credit_ussd_code` | Např. `*104*#` pro O2. Prázdné = kredit se nezjišťuje. |
| **Jak často zjišťovat kredit** `credit_check_hours` | V hodinách, výchozí 24. |

Stejné nastavení v YAML (Konfigurace → ⋮ → Upravit v YAML):

```yaml
gsm_device: /dev/serial/by-id/usb-HUAWEI_HUAWEI_Mobile-if00-port0
gsm_pin: "0000"
allowed_numbers: +420123456789,+420987654321
mqtt_host: core-mosquitto
mqtt_port: 1883
mqtt_username: mqtt
mqtt_password: tajne-heslo
mqtt_send_topic: send_sms
mqtt_receive_topic: sms_received
log_level: info
```

### Staré názvy voleb (verze do 1.3.x)

Do verze 1.3.1 se volby jmenovaly `GSM_Device`, `GSM_PIN`, `GSM_AUTH`, `MQTT_Host`, `MQTT_Port`,
`MQTT_User`, `MQTT_Password`, `MQTT_Send`, `MQTT_Receive` a `ADDON_Logging`. Doplněk je po
aktualizaci sám převede na nové názvy – hodnoty zůstanou, nic není třeba vyplňovat znovu.
V protokolu o tom bude řádek `Settings were converted to the new option names`.
Staré názvy fungují i nadále, kdyby převod z nějakého důvodu neproběhl.

Po spuštění má být na záložce **Protokol** vidět `Modem ready` a `Connected to MQTT`.

### Entity

Doplněk v Home Assistantu sám vytvoří zařízení **SMS modem** (Nastavení → Zařízení a služby → MQTT):

| Entita | Co ukazuje |
|---|---|
| **Signál** | Síla signálu v procentech, obnovuje se každých 5 minut. |
| **Síť** | Stav přihlášení do sítě (domácí síť, roaming, hledá síť…). |
| **Poslední přijatá SMS** | Text poslední přijaté SMS; odesílatel a čas jsou v atributech. |
| **Poslední odeslaná SMS** | Text poslední odeslané SMS; příjemce, čas a výsledek jsou v atributech. |
| **Kredit** | Zůstatek kreditu v Kč – jen když je vyplněný kód pro zjištění kreditu. Celá odpověď operátora je v atributu `text`. |
| **Zjistit kredit** (tlačítko) | Zeptá se operátora hned. |

Když doplněk neběží, entity jsou „nedostupné“. Kredit se zjišťuje krátce po spuštění doplňku
a pak v nastaveném intervalu. Částku doplněk vyčte z odpovědi operátora; kdyby ji v ní
nenašel, entita se nezmění a odpověď je v protokolu.

### PIN a ochrana SIM

PIN se zadá jen tehdy, když si ho SIM vyžádá. Pokud ho SIM odmítne, doplněk skončí
a **stejný PIN už znovu nezkouší**, aby se SIM po třech pokusech nezablokovala.
Stačí v nastavení PIN opravit a doplněk spustit znovu.

## Tvar zpráv

Odeslání SMS – zpráva na téma `send_sms`:

```json
{"to": "+420123456789", "txt": "Text zprávy"}
```

Přijatá SMS – zpráva na tématu `sms_received`:

```json
{"from": "+420123456789", "txt": "Text zprávy"}
```

USSD kód (např. zjištění kreditu) – zpráva na téma `send_sms`:

```json
{"ussd": "*104*#"}
```

Odpověď sítě přijde na téma `sms_received` jako zpráva od odesílatele `USSD`:

```json
{"from": "USSD", "txt": "Vas kredit je 123,45 Kc."}
```

## Příklady

### Zjištění kreditu

```yaml
action: mqtt.publish
data:
  topic: send_sms
  payload: '{"ussd": "*104*#"}'
```

Kód se liší podle operátora (`*104*#` je O2). Odpověď dorazí obvykle do několika sekund;
najdeš ji v protokolu doplňku (`USSD answer: …`) a na tématu `sms_received`.
Povoleno je jen číslo složené z číslic, `*` a `#`. Na odpovědi sítě se seznam povolených
čísel nevztahuje. Vícekrokové nabídky (kde síť čeká na další volbu) doplněk nepodporuje –
první odpověď předá a dialog ukončí.

### Skript pro odeslání SMS

```yaml
alias: Poslat SMS
fields:
  mobile:
    description: Telefonní číslo
    example: "+420123456789"
  txt:
    description: Text zprávy
sequence:
  - action: mqtt.publish
    data:
      topic: send_sms
      payload: "{{ {'to': mobile, 'txt': txt} | to_json }}"
mode: queued
```

Filtr `to_json` zajistí, že zprávu nerozbijí uvozovky ani nové řádky v textu.

Použití v automatizaci:

```yaml
actions:
  - action: script.poslat_sms
    data:
      mobile: "+420123456789"
      txt: "Alarm: otevřené dveře do garáže"
```

### Reakce na přijatou SMS

```yaml
alias: Přijatá SMS
triggers:
  - trigger: mqtt
    topic: sms_received
actions:
  - if:
      - condition: template
        value_template: "{{ trigger.payload_json.txt | lower | trim == 'topeni on' }}"
    then:
      - action: switch.turn_on
        target:
          entity_id: switch.topeni
      - action: mqtt.publish
        data:
          topic: send_sms
          payload: "{{ {'to': trigger.payload_json.from, 'txt': 'Topeni zapnuto'} | to_json }}"
mode: queued
```

## Omezení, o kterých je dobré vědět

- **Diakritika.** SMS se posílají v základní abecedě GSM. Písmena, která v ní nejsou
  (ě š č ř ž ý á í ů ú ť ď ň …), se odešlou bez háčků a čárek; znaky `[ ] { } \ | ~ ^ €`
  se nahradí podobnými. V protokolu je vždy vidět text tak, jak skutečně odešel.
  U **příchozích** SMS s českou diakritikou záleží na modemu – písmena mimo abecedu GSM
  mohou přijít jako otazníky nebo jinak zkomolená. Pro povely proto používej text bez diakritiky.
- **Délka.** Jedna SMS má nejvýše 160 znaků; delší text se zkrátí. Dlouhá příchozí SMS
  složená z více částí přijde jako několik samostatných zpráv.
- **Paměť modemu se maže.** Doplněk při startu smaže všechny SMS uložené v modemu
  a každou přijatou SMS po přečtení také smaže (i ty od nepovolených čísel).
- **Odesílat lze na jakékoli číslo.** Seznam povolených čísel platí jen pro příjem.
  Kdo smí zapisovat na téma `send_sms`, ten může posílat SMS – nedávej přístup k MQTT nikomu cizímu.
- **Texty SMS jsou v protokolu doplňku** (kvůli hledání chyb).
- Doplněk nehlásí zpět do Home Assistantu, zda se SMS podařilo odeslat; výsledek je v protokolu.
- Modem může používat jen jeden doplněk nebo integrace najednou.

## Když něco nefunguje

| V protokolu | Co s tím |
|---|---|
| `Cannot open /dev/…` | Modem není připojený nebo je vybraný špatný port. |
| `The modem does not answer` | Špatný port – vyber jiný port téhož modemu. |
| `No modem selected` | V nastavení není vybraný port modemu. |
| `SIM asks for a PIN…` / `The SIM refused the PIN` | Oprav PIN v nastavení. |
| `SIM is in state 'SIM PUK'` | SIM je zablokovaná, odblokuj ji kódem PUK v telefonu. |
| `MQTT broker refused the connection` | Špatné jméno nebo heslo k MQTT. |
| `Cannot reach MQTT broker` | Špatný MQTT server/port nebo neběží Mosquitto. |
| `SMS from … ignored` | Číslo odesílatele není mezi povolenými čísly (zkopíruj ho z protokolu přesně). |
| `SMS not sent, refused by the modem or network` | Chybí signál, kredit nebo je číslo neplatné. |
| `Connection to the modem was lost` | Modem se odpojil. Zapni u doplňku *Hlídací pes*, aby se sám spustil znovu. |

## Poděkování a licence

Vychází z doplňku [Helios06/sms_gateway](https://github.com/Helios06/sms_gateway)
(autor Helios), licence MIT. Změny oproti původní verzi jsou v seznamu změn.
