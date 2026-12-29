"""XCIPTV uyumlu derin HLS/MP4 akış doğrulama, proxy desteği ve kalite puanlama motoru."""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Iterable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import config

CIPLAK_IP_RE = re.compile(r"^https?://\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?(?:/|$)")
COZUNURLUK_RE = re.compile(r"RESOLUTION=(\d+)x(\d+)")
BANT_GENISLIGI_RE = re.compile(r"BANDWIDTH=(\d+)")
DOGRUDAN_MEDYA_UZANTILARI = (".mp4", ".mkv", ".webm", ".mov", ".ts")
HTML_ISARETLERI = (b"<!doctype", b"<html", b"<head", b"<body", b"<?xml")
MP4_KUTULARI = (b"ftyp", b"moof", b"styp", b"mdat", b"moov")


@dataclass
class AkisAdayi:
    """Bir kanal için tek bir akış adayını temsil eder."""

    url: str
    baslik: str
    extvlcopt: list[str] = field(default_factory=list)
    kaynak: str = "bilinmiyor"
    ozel_mi: bool = False
    kontrol_atla: bool = False


@dataclass
class KontrolSonucu:
    """Bir akış adayının derin doğrulama ve XCIPTV uyumluluk sonucu."""

    aday: AkisAdayi
    calisiyor: bool
    puan: int = -999
    durum: str = "HATA"  # OK, GEO_BLOCK, DEAD, SKIPPED
    sebep: str = ""
    cozunurluk: str = "-"
    gecikme_ms: int = 0
    basliksiz_calisti: bool = False
    http_kodu: int | None = None
    proxy_ile_dogrulandi: bool = False


def proxy_maskele(proxy_url: str) -> str:
    """Loglarda kimlik bilgilerini gizlemek için kullanıcı/şifreyi maskeler."""
    if not proxy_url:
        return ""
    parca = urllib.parse.urlsplit(proxy_url)
    host = parca.hostname or "bilinmiyor"
    port = f":{parca.port}" if parca.port else ""
    return f"{parca.scheme}://***@{host}{port}" if parca.username else f"{parca.scheme}://{host}{port}"


def oturum_olustur(proxy_url: str = "", tekrar_sayisi: int = 1) -> requests.Session:
    """Yeniden deneme (retry), bağlantı havuzu ve opsiyonel proxy ile HTTP oturumu oluşturur."""
    oturum = requests.Session()
    retry = Retry(
        total=2,
        connect=2,
        read=1,
        backoff_factor=0.4,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
        raise_on_status=False,
    )
    adaptor = HTTPAdapter(max_retries=retry, pool_connections=32, pool_maxsize=32)
    oturum.mount("http://", adaptor)
    oturum.mount("https://", adaptor)
    if proxy_url:
        oturum.proxies.update({"http": proxy_url, "https": proxy_url})
    return oturum


def proxy_saglik_kontrolu(proxy_url: str) -> tuple[bool, str]:
    """Tanımlı EU/TR proxy'nin erişilebilirliğini ve çıkış ülkesini doğrular."""
    if not proxy_url or config.PROXY_MODU == "off":
        return False, "Kapalı"
    try:
        with oturum_olustur(proxy_url) as oturum:
            yanit = oturum.get(
                config.PROXY_KONTROL_URL,
                headers={"User-Agent": config.XCIPTV_USER_AGENT},
                timeout=config.ISTEK_ZAMAN_ASIMI,
            )
            if yanit.status_code == 200:
                veri = yanit.json()
                ulke = veri.get("country") or "Bilinmiyor"
                return True, f"Aktif ({ulke} | {proxy_maskele(proxy_url)})"
            return False, f"HTTP {yanit.status_code} ({proxy_maskele(proxy_url)})"
    except Exception as hata:
        return False, f"Erişilemedi: {type(hata).__name__} ({proxy_maskele(proxy_url)})"


def guvenilen_domain_mi(url: str) -> bool:
    sunucu = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(sunucu == d or sunucu.endswith("." + d) for d in config.GUVENILEN_DOMAINLER)


def ciplak_ip_mi(url: str) -> bool:
    return bool(CIPLAK_IP_RE.match(url.strip()))


def gecici_token_icerir_mi(url: str) -> bool:
    sorgu = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    anahtarlar = {k.lower() for k in sorgu}
    return any(p in anahtarlar for p in config.GECICI_TOKEN_PARAMETRELERI)


def github_raw_mi(url: str) -> bool:
    sunucu = (urllib.parse.urlparse(url).hostname or "").lower()
    return sunucu == "raw.githubusercontent.com"


def extvlcopt_basliklari(satirlar: Iterable[str]) -> dict[str, str]:
    basliklar: dict[str, str] = {}
    for satir in satirlar:
        if satir.startswith("#EXTVLCOPT:http-user-agent="):
            basliklar["User-Agent"] = satir.split("=", 1)[1].strip()
        elif satir.startswith("#EXTVLCOPT:http-referrer="):
            basliklar["Referer"] = satir.split("=", 1)[1].strip()
    return basliklar


def _dogrudan_medya_mi(url: str) -> bool:
    yol = urllib.parse.urlparse(url).path.lower()
    return any(yol.endswith(uzanti) for uzanti in DOGRUDAN_MEDYA_UZANTILARI)


def _segment_dogrula(
    oturum: requests.Session,
    segment_url: str,
    basliklar: dict[str, str],
    sifreli_mi: bool,
) -> tuple[bool, str]:
    """HLS medya listesinin son segmentinin gerçekten indirilebilir video verisi olduğunu doğrular."""
    istek_baslik = dict(basliklar)
    istek_baslik["Range"] = "bytes=0-4095"
    try:
        with oturum.get(
            segment_url,
            headers=istek_baslik,
            timeout=config.ISTEK_ZAMAN_ASIMI,
            stream=True,
            allow_redirects=True,
        ) as yanit:
            if yanit.status_code not in (200, 206):
                return False, f"Segment HTTP {yanit.status_code}"
            parca = next(yanit.iter_content(chunk_size=4096), b"")
            if len(parca) < 188:
                return False, "Segment çok kısa/boş"
            alt_kucuk = parca[:64].lstrip().lower()
            if any(alt_kucuk.startswith(h) for h in HTML_ISARETLERI):
                return False, "Segment HTML hata sayfası döndürdü"
            if sifreli_mi:
                return True, "OK (AES-128)"
            ts_gecerli = parca[0] == 0x47 and (len(parca) < 189 or parca[188] == 0x47)
            mp4_gecerli = any(kutu in parca[:64] for kutu in MP4_KUTULARI)
            ses_gecerli = parca.startswith(b"ID3") or (parca[0] == 0xFF and (parca[1] & 0xF0) == 0xF0)
            if ts_gecerli or mp4_gecerli or ses_gecerli:
                return True, "OK"
            for i in range(min(len(parca) - 188, 376)):
                if parca[i] == 0x47 and parca[i + 188] == 0x47:
                    return True, "OK (TS)"
            return False, "Segment geçerli video/TS formatında değil"
    except requests.RequestException as hata:
        return False, f"Segment hatası: {type(hata).__name__}"


def _varyantlari_sirala(icerik: str, temel_url: str) -> list[tuple[int, str, str]]:
    """Master HLS playlist içindeki varyantları çözünürlük/bant genişliğine göre sıralar."""
    satirlar = [s.strip() for s in icerik.splitlines() if s.strip()]
    varyantlar: list[tuple[int, str, str]] = []
    i = 0
    while i < len(satirlar):
        satir = satirlar[i]
        if satir.startswith("#EXT-X-STREAM-INF"):
            coz_eslesme = COZUNURLUK_RE.search(satir)
            bant_eslesme = BANT_GENISLIGI_RE.search(satir)
            yukseklik = int(coz_eslesme.group(2)) if coz_eslesme else 0
            bant = int(bant_eslesme.group(1)) if bant_eslesme else 0
            coz_etiket = f"{yukseklik}p" if yukseklik else "-"
            j = i + 1
            while j < len(satirlar) and satirlar[j].startswith("#"):
                j += 1
            if j < len(satirlar):
                tam_url = urllib.parse.urljoin(temel_url, satirlar[j])
                oncelik = yukseklik * 10_000_000 + bant
                varyantlar.append((oncelik, coz_etiket, tam_url))
            i = j + 1
        else:
            i += 1
    varyantlar.sort(key=lambda x: x[0], reverse=True)
    return varyantlar


def _hls_dogrula(
    oturum: requests.Session,
    url: str,
    basliklar: dict[str, str],
    derinlik: int = 0,
) -> tuple[bool, str, str, str, int | None, int]:
    """HLS manifest + son medya segmentini doğrular."""
    if derinlik > config.MAKS_YONLENDIRME_DERINLIGI:
        return False, "DEAD", "Çok fazla HLS yönlendirmesi", "-", None, 0

    try:
        yanit = oturum.get(
            url,
            headers=basliklar,
            timeout=config.ISTEK_ZAMAN_ASIMI,
            allow_redirects=True,
        )
    except requests.RequestException as hata:
        return False, "DEAD", f"Bağlantı hatası: {type(hata).__name__}", "-", None, 0

    kod = yanit.status_code
    if kod in (403, 451):
        return False, "GEO_BLOCK", f"HTTP {kod} (olası bölge kısıtlaması)", "-", kod, 0
    if kod != 200:
        return False, "DEAD", f"HTTP {kod}", "-", kod, 0

    icerik_tipi = (yanit.headers.get("Content-Type") or "").lower()
    ct_puani = 10 if ("mpegurl" in icerik_tipi or "vnd.apple" in icerik_tipi) else 0

    metin = yanit.content[:250_000].decode("utf-8-sig", errors="ignore").strip()
    if not metin.startswith("#EXTM3U"):
        return False, "DEAD", "Geçersiz M3U8 başlığı", "-", kod, 0

    son_url = yanit.url

    if "#EXT-X-STREAM-INF" in metin:
        varyantlar = _varyantlari_sirala(metin, son_url)
        if not varyantlar:
            return False, "DEAD", "Master playlist içinde varyant yok", "-", kod, ct_puani
        son_sebep = "Varyant doğrulanamadı"
        for _, coz_etiket, varyant_url in varyantlar[:2]:
            ok, durum, sebep, _, v_kod, _ = _hls_dogrula(oturum, varyant_url, basliklar, derinlik + 1)
            if ok:
                return True, "OK", "OK", coz_etiket, v_kod or kod, ct_puani
            if durum == "GEO_BLOCK":
                return False, "GEO_BLOCK", sebep, coz_etiket, v_kod or kod, ct_puani
            son_sebep = sebep
        return False, "DEAD", son_sebep, "-", kod, ct_puani

    if "#EXT-X-ENDLIST" in metin:
        return False, "DEAD", "Yayın sonlanmış (VOD/#EXT-X-ENDLIST)", "-", kod, ct_puani

    segmentler = [
        satir.strip()
        for satir in metin.splitlines()
        if satir.strip() and not satir.strip().startswith("#")
    ]
    if not segmentler:
        return False, "DEAD", "Playlist içinde segment yok", "-", kod, ct_puani

    sifreli_mi = "#EXT-X-KEY" in metin and "METHOD=NONE" not in metin
    son_segment_url = urllib.parse.urljoin(son_url, segmentler[-1])
    seg_ok, seg_sebep = _segment_dogrula(oturum, son_segment_url, basliklar, sifreli_mi)
    if not seg_ok:
        return False, "DEAD", seg_sebep, "-", kod, ct_puani

    return True, "OK", "OK", "-", kod, ct_puani


def _dogrudan_medya_dogrula(
    oturum: requests.Session,
    url: str,
    basliklar: dict[str, str],
) -> tuple[bool, str, str, int | None]:
    """MP4 / MKV gibi doğrudan medya dosyalarını Range isteği ile doğrular."""
    istek_baslik = dict(basliklar)
    istek_baslik["Range"] = "bytes=0-1023"
    try:
        with oturum.get(
            url,
            headers=istek_baslik,
            timeout=config.ISTEK_ZAMAN_ASIMI,
            stream=True,
            allow_redirects=True,
        ) as yanit:
            kod = yanit.status_code
            if kod in (403, 451):
                return False, "GEO_BLOCK", f"HTTP {kod}", kod
            if kod not in (200, 206):
                return False, "DEAD", f"HTTP {kod}", kod
            parca = next(yanit.iter_content(chunk_size=1024), b"")
            if len(parca) < 16:
                return False, "DEAD", "Boş medya dosyası", kod
            if any(parca[:64].lstrip().lower().startswith(h) for h in HTML_ISARETLERI):
                return False, "DEAD", "Medya yerine HTML döndü", kod
            return True, "OK", "OK (Doğrudan Medya)", kod
    except requests.RequestException as hata:
        return False, "DEAD", f"Bağlantı hatası: {type(hata).__name__}", None


def _puan_hesapla(
    aday: AkisAdayi,
    cozunurluk: str,
    gecikme_ms: int,
    basliksiz_calisti: bool,
    ct_puani: int,
) -> int:
    """XCIPTV kararlılığı ve yayın kalitesine göre puan üretir."""
    puan = 40

    if guvenilen_domain_mi(aday.url):
        puan += 35
    if aday.url.lower().startswith("https://"):
        puan += 15
    if basliksiz_calisti:
        puan += 15
    else:
        puan -= 20  # XCIPTV ExoPlayer #EXTVLCOPT başlıklarını sıkça yok sayar

    puan += ct_puani

    if cozunurluk == "1080p":
        puan += 10
    elif cozunurluk == "720p":
        puan += 6
    elif cozunurluk not in ("-", ""):
        puan += 2

    if gecikme_ms < 1500:
        puan += 10
    elif gecikme_ms < 3000:
        puan += 5
    elif gecikme_ms > 5000:
        puan -= 10

    if ciplak_ip_mi(aday.url):
        puan -= 30
    if gecici_token_icerir_mi(aday.url):
        puan -= 20
    if github_raw_mi(aday.url):
        puan -= 15
    if aday.ozel_mi:
        puan += 10

    return puan


def _tek_oturumda_test_et(
    oturum: requests.Session,
    aday: AkisAdayi,
    proxy_kullanildi: bool = False,
) -> KontrolSonucu:
    """Belirtilen oturum (doğrudan veya proxy) üzerinden tek adayı test eder."""
    baslangic = time.monotonic()
    sade_basliklar = {"User-Agent": config.XCIPTV_USER_AGENT}

    if _dogrudan_medya_mi(aday.url):
        ok, durum, sebep, kod = _dogrudan_medya_dogrula(oturum, aday.url, sade_basliklar)
        gecikme = int((time.monotonic() - baslangic) * 1000)
        puan = _puan_hesapla(aday, "MP4", gecikme, True, 10) if ok else -999
        return KontrolSonucu(
            aday=aday,
            calisiyor=ok,
            puan=puan,
            durum=durum,
            sebep=sebep,
            cozunurluk="MP4",
            gecikme_ms=gecikme,
            basliksiz_calisti=ok,
            http_kodu=kod,
            proxy_ile_dogrulandi=proxy_kullanildi and ok,
        )

    ok, durum, sebep, coz, kod, ct_puani = _hls_dogrula(oturum, aday.url, sade_basliklar)
    gecikme = int((time.monotonic() - baslangic) * 1000)
    if ok:
        puan = _puan_hesapla(aday, coz, gecikme, basliksiz_calisti=True, ct_puani=ct_puani)
        return KontrolSonucu(
            aday=aday,
            calisiyor=True,
            puan=puan,
            durum="OK",
            sebep="OK",
            cozunurluk=coz,
            gecikme_ms=gecikme,
            basliksiz_calisti=True,
            http_kodu=kod,
            proxy_ile_dogrulandi=proxy_kullanildi,
        )

    ozel_basliklar = {"User-Agent": config.TARAYICI_USER_AGENT}
    ozel_basliklar.update(extvlcopt_basliklari(aday.extvlcopt))

    if aday.extvlcopt or kod in (403, 406):
        baslangic2 = time.monotonic()
        ok2, durum2, sebep2, coz2, kod2, ct_puani2 = _hls_dogrula(oturum, aday.url, ozel_basliklar)
        gecikme2 = int((time.monotonic() - baslangic2) * 1000)
        if ok2:
            puan = _puan_hesapla(aday, coz2, gecikme2, basliksiz_calisti=False, ct_puani=ct_puani2)
            return KontrolSonucu(
                aday=aday,
                calisiyor=True,
                puan=puan,
                durum="OK",
                sebep="Yalnızca özel User-Agent/Referer ile çalışıyor",
                cozunurluk=coz2,
                gecikme_ms=gecikme2,
                basliksiz_calisti=False,
                http_kodu=kod2,
                proxy_ile_dogrulandi=proxy_kullanildi,
            )
        if durum2 == "GEO_BLOCK":
            durum, sebep, kod = durum2, sebep2, kod2

    return KontrolSonucu(
        aday=aday,
        calisiyor=False,
        puan=-999,
        durum=durum,
        sebep=sebep,
        cozunurluk=coz,
        gecikme_ms=gecikme,
        basliksiz_calisti=False,
        http_kodu=kod,
        proxy_ile_dogrulandi=False,
    )


def adayi_test_et(
    dogrudan_oturum: requests.Session,
    aday: AkisAdayi,
    proxy_oturumu: requests.Session | None = None,
    proxy_modu: str = "auto",
) -> KontrolSonucu:
    """
    Adayı seçili proxy stratejisine göre doğrular:
    - always: Doğrudan EU/TR proxy ile test eder.
    - auto:   Önce doğrudan dener; Geo-Block (403/451) veya hata alırsa EU/TR proxy ile tekrar doğrular.
    - off:    Yalnızca doğrudan test eder.
    """
    if aday.kontrol_atla:
        return KontrolSonucu(
            aday=aday,
            calisiyor=True,
            puan=100,
            durum="SKIPPED",
            sebep="#NOCHECK ile korundu",
            basliksiz_calisti=not aday.extvlcopt,
        )

    if proxy_oturumu is not None and proxy_modu == "always":
        return _tek_oturumda_test_et(proxy_oturumu, aday, proxy_kullanildi=True)

    sonuc = _tek_oturumda_test_et(dogrudan_oturum, aday, proxy_kullanildi=False)
    if sonuc.calisiyor or proxy_oturumu is None or proxy_modu == "off":
        return sonuc

    # auto modunda: ABD runner'dan 403/451 veya bağlantı/timeout alan akışı EU/TR proxy üzerinden doğrula
    proxy_sonuc = _tek_oturumda_test_et(proxy_oturumu, aday, proxy_kullanildi=True)
    if proxy_sonuc.calisiyor:
        return proxy_sonuc
    return proxy_sonuc if sonuc.durum == "GEO_BLOCK" else sonuc


def en_iyi_adayi_sec(
    dogrudan_oturum: requests.Session,
    adaylar: list[AkisAdayi],
    proxy_oturumu: requests.Session | None = None,
    proxy_modu: str = "auto",
) -> tuple[KontrolSonucu | None, list[KontrolSonucu]]:
    """Adayları ön-sıralamadan geçirip test eder ve en yüksek XCIPTV puanlı akışı seçer."""
    if not adaylar:
        return None, []

    gorulen: set[str] = set()
    tekil_adaylar: list[AkisAdayi] = []
    for aday in adaylar:
        anahtar = aday.url.strip()
        if anahtar not in gorulen:
            gorulen.add(anahtar)
            tekil_adaylar.append(aday)

    def on_oncelik(a: AkisAdayi) -> int:
        s = 0
        if a.kontrol_atla:
            s += 200
        if a.ozel_mi:
            s += 40
        if guvenilen_domain_mi(a.url):
            s += 50
        if a.url.lower().startswith("https://"):
            s += 15
        if not a.extvlcopt:
            s += 10
        if ciplak_ip_mi(a.url):
            s -= 40
        if gecici_token_icerir_mi(a.url):
            s -= 25
        if github_raw_mi(a.url):
            s -= 15
        return s

    tekil_adaylar.sort(key=on_oncelik, reverse=True)

    sonuclar: list[KontrolSonucu] = []
    en_iyi: KontrolSonucu | None = None

    for aday in tekil_adaylar[:8]:
        sonuc = adayi_test_et(dogrudan_oturum, aday, proxy_oturumu=proxy_oturumu, proxy_modu=proxy_modu)
        sonuclar.append(sonuc)
        if sonuc.calisiyor:
            if en_iyi is None or sonuc.puan > en_iyi.puan:
                en_iyi = sonuc
            if en_iyi.puan >= 95 and en_iyi.basliksiz_calisti:
                break

    return en_iyi, sonuclar
