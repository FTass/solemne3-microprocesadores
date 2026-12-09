from datetime import datetime, timedelta, timezone

from puente.senales_led import SenalesLed


def test_listo_necesita_latido_y_una_lectura_confirmada_reciente():
    ahora = datetime.now(timezone.utc)
    senales = SenalesLed("eq07")
    senales.observar("lider", {"lider": "raspi", "ts": ahora.isoformat()}, ahora)
    assert senales.siguiente(ahora) is None

    vieja = ahora - timedelta(seconds=15)
    senales.observar("recibido", {"ts": vieja.isoformat()}, ahora)
    assert senales.siguiente(ahora) is None
    senales.observar("recibido", {"ts": ahora.isoformat()}, ahora)
    assert senales.siguiente(ahora) == "listo"
    senales.enviado("listo")
    assert senales.siguiente(ahora) is None


def test_cambio_lider_avisa_una_vez_y_descarta_latidos_viejos():
    ahora = datetime.now(timezone.utc)
    senales = SenalesLed("eq07")
    senales.observar("lider", {"lider": "raspi", "ts": ahora.isoformat()}, ahora)
    despues = ahora + timedelta(seconds=5)
    senales.observar("lider", {"lider": "pc", "ts": despues.isoformat()}, despues)
    assert senales.siguiente(despues) == "cambio_lider"
    senales.enviado("cambio_lider")
    senales.observar("lider", {"lider": "raspi", "ts": ahora.isoformat()}, despues)
    assert senales.lider == "pc"
    assert senales.siguiente(despues) is None
