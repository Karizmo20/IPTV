"""IPTV2 yapılandırma, kanal listesi, EPG ve proxy ayarları."""

from __future__ import annotations

import os

# Ana ve yedek M3U kaynakları (adaylar toplanır ve kalite/XCIPTV puanına göre seçilir)
IPTV_ORG_KAYNAKLAR: list[str] = [
    "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/tr.m3u",
    "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/be.m3u",
    "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/nl.m3u",
]

EK_KAYNAKLAR: list[str] = [
    "https://raw.githubusercontent.com/umutderler66/turkiye-iptv-m3u-m3u8/main/kanallar.m3u",
]

LOGO_KAYNAK: str = "https://raw.githubusercontent.com/iptv-org/database/master/data/logos.csv"

# EPG (Yayın Akışı Rehberi) XMLTV kaynakları
# XCIPTV hem x-tvg-url hem url-tvg başlıklarını destekler; aktif kaynaklar başlığa yazılır.
EPG_KAYNAKLARI: list[str] = [
    "https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_TR3.xml.gz",
]
EPG_ZAMAN_ASIMI: int = 30

# Avrupa / Türkiye lokasyonlu doğrulama proxy ayarları (GitHub Secrets üzerinden verilir)
# Örnek formatlar:
#   http://kullanici:sifre@tr-proxy.ornek.com:8080
#   socks5h://kullanici:sifre@eu-proxy.ornek.com:1080
PROXY_URL: str = os.environ.get("IPTV_PROXY_URL", "").strip()
# Modlar:
#   "auto"   -> Önce doğrudan dener; 403/451 (Geo-Block) veya hata alırsa EU/TR proxy ile tekrar doğrular.
#   "always" -> Tüm akış kontrollerini doğrudan EU/TR proxy üzerinden yapar.
#   "off"    -> Proxy tanımlı olsa bile kullanmaz.
PROXY_MODU: str = os.environ.get("IPTV_PROXY_MODE", "auto").strip().lower()
PROXY_KONTROL_URL: str = "https://api.country.is/"

OZEL_DOSYA: str = "ozel.m3u"
CIKTI_DOSYA: str = "turk.m3u"

# Ağ ve eşzamanlılık ayarları
ISTEK_ZAMAN_ASIMI: int = 8
KAYNAK_ZAMAN_ASIMI: int = 25
MAKS_ISCI: int = 12
MAKS_YONLENDIRME_DERINLIGI: int = 3

# XCIPTV / ExoPlayer uyumlu standart User-Agent (tarayıcı yerine oynatıcı davranışı)
XCIPTV_USER_AGENT: str = "ExoPlayerLib/2.19.1 (Linux; Android 13) IPTV2Checker/2.1"
TARAYICI_USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Kanal sırası ve XCIPTV için kategori (group-title) eşleştirmesi
# Format: (tvg_id_koku, kategori)
KANAL_TANIMLARI: list[tuple[str, str]] = [
    ("KarizmoTV", "Özel"),
    # Ulusal
    ("TRT1", "Ulusal"),
    ("ATV", "Ulusal"),
    ("KanalD", "Ulusal"),
    ("ShowTV", "Ulusal"),
    ("StarTV", "Ulusal"),
    ("NOW", "Ulusal"),
    ("TV8", "Ulusal"),
    ("Kanal7", "Ulusal"),
    ("BeyazTV", "Ulusal"),
    ("360", "Ulusal"),
    # Haber
    ("TRTHaber", "Haber"),
    ("NTV", "Haber"),
    ("CNNTurk", "Haber"),
    ("HaberturkTV", "Haber"),
    ("AHaber", "Haber"),
    ("HalkTV", "Haber"),
    ("SozcuTV", "Haber"),
    ("TGRTHaber", "Haber"),
    ("24TV", "Haber"),
    ("HaberGlobal", "Haber"),
    # Spor
    ("TRTSpor", "Spor"),
    ("ASpor", "Spor"),
    ("HTSporTV", "Spor"),
    # Belgesel
    ("TRTBelgesel", "Belgesel"),
    # Çocuk
    ("TRTCocuk", "Çocuk"),
    ("MinikaCocuk", "Çocuk"),
    ("CartoonNetwork", "Çocuk"),
    ("DisneyJr", "Çocuk"),
    # Müzik & Yaşam
    ("TRTMuzik", "Müzik"),
    ("TRTWorld", "Haber"),
    ("DiyanetTV", "Yaşam"),
    ("CiftciTV", "Yaşam"),
]

# ozel.m3u'dan gelen ek kanallar için kategori eşleştirmesi
OZEL_KATEGORILER: dict[str, str] = {
    "karizmotv": "Özel",
    "tivibuspor": "Spor",
    "beinsports1turk": "Spor",
    "beinsports2turk": "Spor",
    "beinsports3turk": "Spor",
    "beinsports4turk": "Spor",
    "tlc": "Yaşam",
    "dmax": "Belgesel",
    "yabantv": "Belgesel",
    "kanal26": "Ulusal",
}

# Ek kaynaklar ve EPG kanal eşleştirmesi için alternatif kanal adları (normalize edilmiş)
KANAL_ES_ANLAMLILAR: dict[str, list[str]] = {
    "trt1": ["trt1", "trt1hd"],
    "atv": ["atv", "atvhd"],
    "kanald": ["kanald", "kanaldhd"],
    "showtv": ["showtv", "showtvhd", "show"],
    "startv": ["startv", "startvhd", "star"],
    "now": ["now", "nowtv", "nowhd", "fox", "foxtv"],
    "tv8": ["tv8", "tv8hd"],
    "kanal7": ["kanal7", "kanal7hd"],
    "beyaztv": ["beyaztv", "beyaztvhd"],
    "360": ["360", "360tv", "tv360"],
    "trthaber": ["trthaber", "trthaberhd"],
    "ntv": ["ntv", "ntvhd"],
    "cnnturk": ["cnnturk", "cnnturkhd", "cnn"],
    "haberturktv": ["haberturktv", "haberturk", "haberturkhd"],
    "ahaber": ["ahaber", "ahaberhd"],
    "halktv": ["halktv", "halktvhd"],
    "sozcutv": ["sozcutv", "sozcu", "szctv", "szc"],
    "tgrthaber": ["tgrthaber", "tgrthaberhd"],
    "24tv": ["24tv", "tv24", "tr24tv", "24", "yirmidorttv"],
    "haberglobal": ["haberglobal", "haberglobalhd"],
    "trtspor": ["trtspor", "trtsporhd", "trtspor1"],
    "aspor": ["aspor", "asporhd"],
    "htsportv": ["htsportv", "htspor", "htsporhd"],
    "trtbelgesel": ["trtbelgesel", "trtbelgeselhd"],
    "trtcocuk": ["trtcocuk", "trtcocukhd"],
    "minikacocuk": ["minikacocuk", "minikagococuk"],
    "cartoonnetwork": ["cartoonnetwork", "cartoonnetworktr"],
    "disneyjr": ["disneyjr", "disneyjunior"],
    "trtmuzik": ["trtmuzik", "trtmuzikhd"],
    "trtworld": ["trtworld", "trtworldhd"],
    "diyanettv": ["diyanettv", "trtdiyanettv"],
    "ciftcitv": ["ciftcitv"],
    "tivibuspor": ["tivibuspor", "tivibusporhd", "tivibuspor1"],
    "beinsports1turk": ["beinsports1turk", "beinsports1", "beinsport1"],
    "beinsports2turk": ["beinsports2turk", "beinsports2", "beinsport2"],
    "beinsports3turk": ["beinsports3turk", "beinsports3", "beinsport3"],
    "beinsports4turk": ["beinsports4turk", "beinsports4", "beinsport4"],
    "tlc": ["tlc", "tlchd", "tlcturkiye"],
    "dmax": ["dmax", "dmaxhd", "dmaxturkiye"],
    "yabantv": ["yabantv"],
    "kanal26": ["kanal26"],
}

# Resmi / kararlı Türk yayın CDN'leri (yüksek puan alır ve ek kaynaklarda güvenilir sayılır)
GUVENILEN_DOMAINLER: tuple[str, ...] = (
    "medya.trt.com.tr",
    "ercdn.net",
    "daioncdn.net",
    "dygdigital.com",
    "mncdn.com",
    "tgrthaber.com",
    "tjk.org",
    "artidijitalmedya.com",
    "mediatriple.net",
    "tv.ensonhaber.com",
)

# XCIPTV'de sık kopmaya neden olan geçici oturum / hash parametreleri
GECICI_TOKEN_PARAMETRELERI: tuple[str, ...] = (
    "nimblesessionid",
    "wmsauthsign",
    "hash",
    "sid",
    "token",
    "expires",
    "exp",
)

YASAKLI_LOGO_UZANTILARI: tuple[str, ...] = (".svg",)
