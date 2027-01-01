"""/wifi: ESP32 kartıyla Wi-Fi CSI üzerinden oda doluluk algılama.

Kart durumunu birkaç saniyede bir POST /wifi/veri ile gönderir.
Sayfa /wifi, anlık durum /wifi/durum, saatlik geçmiş /wifi/gecmis.
Geçmiş SQLite'ta tutulur (Render ücretsiz katmanında yeniden başlatmada silinir).
"""
import os, sqlite3, threading, time
from datetime import datetime, timedelta, timezone
from flask import Blueprint, jsonify, request, render_template, current_app

TR = timezone(timedelta(hours=3))
DB = "wifi_gecmis.db"
ADLAR = {-1: "veri yok", 0: "boş", 1: "hareketsiz", 2: "hareketli"}
ZAMAN_ASIMI = 15  # s: bu kadar veri gelmezse "veri yok"

bp = Blueprint("wifi", __name__)
kilit = threading.Lock()
son = {"kod": None, "zaman": 0.0, "ham": {}}
acik = {"id": None, "kod": None}


def _db():
    c = sqlite3.connect(DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS parca (id INTEGER PRIMARY KEY, bas REAL, bit REAL, kod INTEGER)")
    return c


def _anahtar():
    return current_app.config.get("WIFI_API_KEY")


@bp.post("/wifi/veri")
def veri():
    if request.headers.get("X-API-Key") != _anahtar():
        return jsonify(durum="hata", mesaj="yetkisiz"), 401
    j = request.get_json(silent=True) or {}
    try:
        kod = int(j.get("kod", -1))
    except (TypeError, ValueError):
        return jsonify(durum="hata"), 400
    simdi = time.time()
    with kilit:
        onceki = son["zaman"]
        son.update(kod=kod, zaman=simdi, ham={k: j.get(k) for k in ("skor", "esik", "seviye", "rssi", "hz")})
        c = _db()
        # uzun kesintiden sonra açık parçayı sürdürme
        if acik["id"] and simdi - onceki > ZAMAN_ASIMI:
            acik.update(id=None, kod=None)
        if kod in (0, 1, 2):
            if acik["id"] and kod == acik["kod"]:
                c.execute("UPDATE parca SET bit=? WHERE id=?", (simdi, acik["id"]))
            else:
                if acik["id"]:
                    c.execute("UPDATE parca SET bit=? WHERE id=?", (simdi, acik["id"]))
                yeni = c.execute("INSERT INTO parca (bas, bit, kod) VALUES (?,?,?)", (simdi, simdi, kod)).lastrowid
                acik.update(id=yeni, kod=kod)
        c.commit(); c.close()
    return jsonify(durum="ok")


@bp.get("/wifi")
@bp.get("/wifi/")
def sayfa():
    return render_template("wifi.html")


@bp.get("/wifi/durum")
def durum():
    with kilit:
        s = {"kod": son["kod"], "zaman": son["zaman"], "ham": dict(son["ham"])}
    canli = s["kod"] is not None and time.time() - s["zaman"] < ZAMAN_ASIMI
    kod = s["kod"] if canli else -1
    return jsonify(kod=kod, durum=ADLAR.get(kod, "veri yok"), canli=canli,
                   son_okuma=datetime.fromtimestamp(s["zaman"], TR).strftime("%H:%M:%S") if s["zaman"] else None,
                   **s["ham"])


@bp.get("/wifi/gecmis")
def gecmis():
    gun = request.args.get("gun") or datetime.now(TR).strftime("%Y-%m-%d")
    try:
        g0 = datetime.strptime(gun, "%Y-%m-%d").replace(tzinfo=TR)
    except ValueError:
        return jsonify(durum="hata"), 400
    t0 = g0.timestamp(); t1 = t0 + 86400
    c = _db()
    rows = c.execute("SELECT bas, bit, kod FROM parca WHERE bit>? AND bas<? ORDER BY bas", (t0, t1)).fetchall()
    gunler = sorted({datetime.fromtimestamp(r[0], TR).strftime("%Y-%m-%d")
                     for r in c.execute("SELECT bas FROM parca")}, reverse=True)[:14]
    c.close()
    saat = lambda t: datetime.fromtimestamp(t, TR).strftime("%H:%M:%S")
    saatler = []
    for h in range(24):
        a, b = t0 + h * 3600, t0 + (h + 1) * 3600
        dk = {"hareketli": 0.0, "hareketsiz": 0.0, "bos": 0.0}
        parcalar = []
        for bas, bit, kod in rows:
            x, y = max(bas, a), min(bit, b)
            if y - x < 1:
                continue
            dk[["bos", "hareketsiz", "hareketli"][kod]] += (y - x) / 60
            parcalar.append({"bas": saat(x), "bit": saat(y), "durum": ADLAR[kod], "sn": round(y - x)})
        saatler.append({"saat": h, "dk": {k: round(v, 1) for k, v in dk.items()}, "parcalar": parcalar})
    return jsonify(gun=gun, saatler=saatler, gunler=gunler)
