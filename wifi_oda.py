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
        son.update(kod=kod, zaman=simdi, ham={k: j.get(k) for k in ("skor", "esik", "seviye", "rssi", "hz", "kalib", "kalib_suruyor", "nokta", "bos_kalibreli")})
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
        cevap = {"durum": "ok"}
        if bekleyen["komut"] and simdi - bekleyen["zaman"] < 60:
            cevap["komut"] = bekleyen["komut"]
        bekleyen.update(komut=None, zaman=0)
    return jsonify(cevap)


KOMUTLAR = {"bos": "boş oda kalibrasyonu", "hrk": "hareketsiz noktası ekleme", "sil": "hareketsiz noktalarını silme"}
bekleyen = {"komut": None, "zaman": 0}
hatali = {}  # ip -> [zamanlar]


@bp.post("/wifi/kalibre")
def kalibre():
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
    simdi = time.time()
    hatali[ip] = [t for t in hatali.get(ip, []) if simdi - t < 600]
    if len(hatali[ip]) >= 5:
        return jsonify(durum="hata", mesaj="Çok fazla hatalı deneme. 10 dakika sonra tekrar deneyin."), 429
    j = request.get_json(silent=True) or {}
    if str(j.get("sifre", "")) != os.environ.get("WIFI_KALIB_SIFRE", "1234"):
        hatali[ip].append(simdi)
        return jsonify(durum="hata", mesaj="Şifre yanlış."), 403
    komut = j.get("komut")
    if komut not in KOMUTLAR:
        return jsonify(durum="hata", mesaj="Geçersiz komut."), 400
    with kilit:
        if not (son["kod"] is not None and simdi - son["zaman"] < ZAMAN_ASIMI):
            return jsonify(durum="hata", mesaj="Kart şu an bağlı değil."), 409
        bekleyen.update(komut=komut, zaman=simdi)
    return jsonify(durum="ok", mesaj=KOMUTLAR[komut].capitalize() + " isteği karta gönderiliyor.")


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
    """Seçilen günün durum değişimleri: her satır bir durumun başladığı ve bittiği dakika."""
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
    # 20 s'den kısa sıçramaları önceki duruma kat, aynı durumda ardışık parçaları birleştir
    def birlestir(liste):
        out = []
        for o in liste:
            if out and out[-1]["kod"] == o["kod"] and o["bas"] - out[-1]["bit"] <= ZAMAN_ASIMI:
                out[-1]["bit"] = o["bit"]
            else:
                out.append(dict(o))
        return out
    olay = birlestir([{"bas": max(b, t0), "bit": min(e, t1), "kod": k} for b, e, k in rows])
    temiz = []
    for o in olay:
        if temiz and o["bit"] - o["bas"] < 20 and o["bas"] - temiz[-1]["bit"] <= ZAMAN_ASIMI:
            temiz[-1]["bit"] = o["bit"]
        else:
            temiz.append(o)
    olay = birlestir(temiz)
    dk = lambda t: datetime.fromtimestamp(t, TR).strftime("%H:%M")
    simdi = time.time()
    liste = [{"bas": dk(o["bas"]), "bit": dk(o["bit"]), "durum": ADLAR[o["kod"]],
              "dakika": max(1, round((o["bit"] - o["bas"]) / 60)), "suruyor": simdi - o["bit"] < ZAMAN_ASIMI}
             for o in olay]
    toplam = {ADLAR[k]: round(sum(o["bit"] - o["bas"] for o in olay if o["kod"] == k) / 60) for k in (0, 1, 2)}
    return jsonify(gun=gun, olaylar=liste[::-1], toplam=toplam, gunler=gunler)
