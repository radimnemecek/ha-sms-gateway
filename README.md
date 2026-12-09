# SMS Gateway – doplněk pro Home Assistant

Repozitář doplňků pro Home Assistant s jedním doplňkem: **SMS Gateway**.
Doplněk posílá a přijímá SMS přes USB GSM modem (např. Huawei E3131) a s Home Assistantem
si povídá přes MQTT – automatizace tak mohou posílat SMS a reagovat na příchozí.

Vychází z doplňku [Helios06/sms_gateway](https://github.com/Helios06/sms_gateway) (licence MIT)
a opravuje v něm řadu chyb – viz [seznam změn](sms_gateway/CHANGELOG.md).
Návod k nastavení a příklady automatizací: [sms_gateway/DOCS.md](sms_gateway/DOCS.md).

## Instalace

Potřebuješ Home Assistant OS (nebo Supervised), doplněk **Mosquitto broker** a integraci **MQTT**.

1. V Home Assistantu otevři **Nastavení → Doplňky → Obchod s doplňky**.
2. Vpravo nahoře **⋮ → Repozitáře**, vlož adresu a potvrď **Přidat**:

   ```
   https://github.com/radimnemecek/ha-sms-gateway
   ```

3. Zavři okno, případně stránku obnov. Dole se objeví sekce *SMS Gateway add-on repository*
   s doplňkem **SMS Gateway** → **Instalovat**. Home Assistant si doplněk sestaví sám, trvá to pár minut.
4. Na záložce **Konfigurace** vyber modem, vyplň povolená čísla a přihlášení k MQTT, pak **Spustit**.
   Na záložce **Protokol** má být řádek `Modem ready` a `Connected to MQTT`.

Aktualizace: když tu vyjde nová verze, Home Assistant ji nabídne stejně jako u ostatních doplňků.

### Přechod z ručně nakopírovaného (místního) doplňku

Doplněk z tohoto repozitáře je pro Home Assistant jiný doplněk než ten ve složce `addons`,
i když se jmenuje stejně. Nastavení se nepřenese samo, ale doplněk rozumí i starým názvům voleb a sám je převede na nové:

1. U starého doplňku: **Konfigurace → ⋮ → Upravit v YAML**, celý text si zkopíruj.
2. Starý doplněk **zastav** a vypni u něj *Spustit při startu* (modem může používat jen jeden doplněk).
3. Nainstaluj doplněk z tohoto repozitáře, na záložce **Konfigurace → ⋮ → Upravit v YAML**
   vlož zkopírovaný text, ulož a spusť.
4. Až ověříš odeslání i příjem SMS, starý doplněk odinstaluj a složku `sms_gateway`
   ze sdílené složky `addons` smaž.

Automatizace a skripty není třeba měnit – témata MQTT i tvar zpráv zůstávají stejné.

## Pro vývojáře

Sestavení obrazu ručně:

```
docker build --build-arg BUILD_FROM=ghcr.io/home-assistant/aarch64-base:3.23 -t sms-gateway sms_gateway
```

Testy běží proti simulovanému modemu (bez SIM a bez hardwaru), nejsnáze v sestaveném obrazu:

```
docker run --rm --entrypoint "" -v "$PWD":/repo:ro sms-gateway python3 /repo/tests/test_gsm.py
docker run --rm --entrypoint "" -v "$PWD":/repo:ro sms-gateway sh -c "apk add -q mosquitto mosquitto-clients && python3 /repo/tests/test_e2e.py"
```

## Licence

MIT, viz [LICENSE](LICENSE). Původní autor: Helios (Helios06).
