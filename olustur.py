"""IPTV2 M3U liste oluşturucu, EPG eşleştirici, EU/TR proxy destekli XCIPTV optimize edici."""

from __future__ import annotations

import csv
import gzip
import io
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

import config
from kontrol import (
    AkisAdayi,
    KontrolSonucu,
    en_iyi_adayi_sec,
    guvenilen_domain_mi,
    oturum_olustur,
    proxy_saglik_kontrolu,
)

TVG_ID_RE = re.compile(r'tvg-id="([^"]*)"', re.IGNORECASE)
TVG_LOGO_RE = re.compile(r'tvg-logo="([^"]*)"', re.IGNORECASE)
GROUP_TITLE_RE = re.compile(r'group-title="([^"]*)"', re.IGNORECASE)
PARANTEZ_RE = re.compile(r"\s*(\(\d+p\)|\[[^\]]*\])")
TURKCE_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def log(mesaj: str) -> None:
    print(mesaj, flush=True)


def metin_sadelestir(metin: str) -> str:
    """Kanal adını karşılaştırma için Türkçe-duyarlı alfanümerik forma çevirir."""
    temiz = re.sub(r"\(.*?\)|\[.*?\]", "", metin)
    temiz = temiz.replace("İ", "i").replace("I", "i").translate(TURKCE_MAP).lower()
    return re.sub(r"[^a-z0-9]", "", temiz)


def tvg_id_ayikla(extinf: str) -> tuple[str, str]:
    """#EXTINF satırından (tam_id, kok_id) ikilisini güvenle çıkarır."""
    eslesme = TVG_ID_RE.search(extinf)
    if not eslesme:
        return "", ""
    ham = eslesme.group(1).strip()
    temiz_tam = ham.split("@", 1)[0].strip()
    kok = temiz_tam.split(".", 1)[0].strip()
    return temiz_tam, kok


def logo_ayikla(extinf: str) -> str:
    eslesme = TVG_LOGO_RE.search(extinf)
    return eslesme.group(1).strip() if eslesme else ""


def group_title_ayikla(extinf: str) -> str:
    eslesme = GROUP_TITLE_RE.search(extinf)
    return eslesme.group(1).strip() if eslesme else ""


def kanal_adi_temizle(extinf: str) -> str:
    ham_ad = extinf.split(",", 1)[-1].strip() if "," in extinf else ""
    return PARANTEZ_RE.sub("", ham_ad).strip()


def m3u_ayristir(
    metin: str,
    kaynak_adi: str,
    ozel_mi: bool = False,
) -> list[tuple[str, str, AkisAdayi]]:
    """M3U içeriğini güvenle ayrıştırır; tvg-id boş olsa bile özel kanalları korur."""
    kayitlar: list[tuple[str, str, AkisAdayi]] = []
    baslik: str | None = None
    extvlcopt: list[str] = []
    kontrol_atla = False

    for ham_satir in metin.splitlines():
        satir = ham_satir.strip()
        if not satir:
            continue
        if satir.upper() == "#NOCHECK":
            kontrol_atla = True
            continue
        if satir.startswith("#EXTINF"):
            baslik = satir
            extvlcopt = []
            continue
        if baslik is None:
            continue
        if satir.startswith("#EXTVLCOPT:"):
            extvlcopt.append(satir)
            continue
        if satir.startswith("#"):
            continue

        url = satir.split("#", 1)[0].strip()
        if not url.startswith(("http://", "https://")):
            baslik = None
            extvlcopt = []
            kontrol_atla = False
            continue

        _, kok = tvg_id_ayikla(baslik)
        ad = kanal_adi_temizle(baslik)
        sade_ad = metin_sadelestir(ad)
        etkin_kok = kok or (sade_ad if ozel_mi else "")
        aday = AkisAdayi(
            url=url,
            baslik=baslik,
            extvlcopt=list(extvlcopt),
            kaynak=kaynak_adi,
            ozel_mi=ozel_mi,
            kontrol_atla=kontrol_atla or (ozel_mi and ".ev" in baslik),
        )
        kayitlar.append((etkin_kok.lower(), sade_ad, aday))
        baslik = None
        extvlcopt = []
        kontrol_atla = False

    return kayitlar


def metin_indir(oturum: requests.Session, url: str, maks_mb: int = 15) -> str:
    """Metin kaynaklarını toplam süre ve boyut sınırıyla güvenli indirir."""
    bitis = time.monotonic() + min(config.KAYNAK_ZAMAN_ASIMI, 20)
    maks_bayt = maks_mb * 1024 * 1024
    try:
        with oturum.get(
            url,
            headers={"User-Agent": config.TARAYICI_USER_AGENT},
            timeout=(8, 12),
            stream=True,
        ) as yanit:
            yanit.raise_for_status()
            tampon = bytearray()
            for parca in yanit.iter_content(chunk_size=65536):
                if parca:
                    tampon.extend(parca)
                if len(tampon) >= maks_bayt or time.monotonic() > bitis:
                    break
            return bytes(tampon).decode("utf-8-sig", errors="ignore")
    except requests.RequestException as hata:
        print(f"UYARI: Kaynak indirilemedi ({url}): {hata}", file=sys.stderr, flush=True)
        return ""


def _epg_kanallari_akistan_oku(oturum: requests.Session, url: str) -> dict[str, str]:
    """
    XMLTV (.xml veya .xml.gz) dosyasının tamamını indirmeden akıştan okur.
    İlk <programme> etiketini gördüğü anda bağlantıyı keser (~1-2 saniye sürer).
    """
    harita: dict[str, str] = {}
    bitis = time.monotonic() + min(config.EPG_ZAMAN_ASIMI, 15)
    try:
        with oturum.get(
            url,
            headers={"User-Agent": config.TARAYICI_USER_AGENT},
            timeout=(6, 10),
            stream=True,
        ) as yanit:
            yanit.raise_for_status()
            ilk_parca = yanit.raw.read(2)
            if not ilk_parca:
                return {}

            class _OnEkAkis(io.RawIOBase):
                def __init__(self, on_ek: bytes, kaynak):
                    self._on_ek = on_ek
                    self._kaynak = kaynak

                def readable(self) -> bool:
                    return True

                def read(self, size: int = -1) -> bytes:
                    if time.monotonic() > bitis:
                        raise TimeoutError("EPG okuma süresi aşıldı")
                    if self._on_ek:
                        if size < 0 or size >= len(self._on_ek):
                            veri, self._on_ek = self._on_ek, b""
                            return veri
                        veri, self._on_ek = self._on_ek[:size], self._on_ek[size:]
                        return veri
                    return self._kaynak.read(size if size > 0 else 16384)

            ham_akis = _OnEkAkis(ilk_parca, yanit.raw)
            okuyucu: io.IOBase = gzip.GzipFile(fileobj=ham_akis) if ilk_parca == b"\x1f\x8b" else ham_akis
            for _, eleman in ET.iterparse(okuyucu, events=("end",)):
                if time.monotonic() > bitis:
                    break
                etiket = eleman.tag.rsplit("}", 1)[-1].lower()
                if etiket == "programme":
                    break
                if etiket == "channel":
                    kanal_id = (eleman.attrib.get("id") or "").strip()
                    if kanal_id:
                        harita.setdefault(kanal_id.lower(), kanal_id)
                        id_kok = re.sub(r"\.[a-z]{2,3}$", "", kanal_id, flags=re.IGNORECASE)
                        sade_id = metin_sadelestir(id_kok)
                        if sade_id:
                            harita.setdefault(sade_id, kanal_id)
                        for alt in eleman:
                            if alt.tag.rsplit("}", 1)[-1].lower() == "display-name" and alt.text:
                                sade = metin_sadelestir(alt.text)
                                if sade:
                                    harita.setdefault(sade, kanal_id)
                    eleman.clear()
    except Exception as hata:
        print(f"UYARI: EPG kaynağı okunamadı ({url}): {hata}", file=sys.stderr, flush=True)
    return harita


def epg_kaynaklarini_yukle(oturum: requests.Session) -> tuple[list[str], dict[str, str]]:
    """Aktif EPG XMLTV kaynaklarını akıştan hızlıca doğrular ve kanal ID haritası çıkarır."""
    aktif_urller: list[str] = []
    epg_haritasi: dict[str, str] = {}

    for url in config.EPG_KAYNAKLARI:
        log(f"EPG kontrol ediliyor: {url}")
        bulunan = _epg_kanallari_akistan_oku(oturum, url)
        if bulunan:
            aktif_urller.append(url)
            for anahtar, kanal_id in bulunan.items():
                epg_haritasi.setdefault(anahtar, kanal_id)

    return aktif_urller, epg_haritasi


def epg_tvg_id_coz(
    kok: str,
    mevcut_tam_id: str,
    kanal_adi: str,
    epg_haritasi: dict[str, str],
) -> tuple[str, bool]:
    """Kanalı XMLTV içindeki kesin channel id ile eşleştirir."""
    if not epg_haritasi:
        return mevcut_tam_id or f"{kok}.tr", False

    aday_anahtarlar: list[str] = []
    if mevcut_tam_id:
        aday_anahtarlar.append(mevcut_tam_id.lower())
        id_kok = re.sub(r"\.[a-z]{2,3}$", "", mevcut_tam_id, flags=re.IGNORECASE)
        aday_anahtarlar.append(metin_sadelestir(id_kok))
    aday_anahtarlar.append(metin_sadelestir(kok))
    aday_anahtarlar.append(metin_sadelestir(kanal_adi))
    aday_anahtarlar.extend(config.KANAL_ES_ANLAMLILAR.get(kok.lower(), []))

    for anahtar in aday_anahtarlar:
        if anahtar and anahtar in epg_haritasi:
            return epg_haritasi[anahtar], True

    return mevcut_tam_id or f"{kok}.tr", False


def logolari_yukle(oturum: requests.Session) -> dict[str, str]:
    """iptv-org logos.csv dosyasından SVG olmayan, büyük/küçük harf duyarsız logo haritası üretir."""
    metin = metin_indir(oturum, config.LOGO_KAYNAK)
    if not metin:
        return {}
    logolar: dict[str, str] = {}
    for satir in csv.DictReader(io.StringIO(metin)):
        kanal = (satir.get("channel") or "").strip()
        url = (satir.get("url") or "").strip()
        fmt = (satir.get("format") or "").upper()
        if not kanal or not url or fmt == "SVG":
            continue
        if any(url.lower().split("?")[0].endswith(u) for u in config.YASAKLI_LOGO_UZANTILARI):
            continue
        ad, _, ulke = kanal.partition(".")
        if ulke.lower() == "tr":
            logolar.setdefault(ad.lower(), url)
    return logolar


def extinf_olustur(
    tvg_id: str,
    kanal_adi: str,
    logo: str,
    kategori: str,
) -> str:
    """XCIPTV ve EPG uyumlu temiz #EXTINF satırı üretir."""
    parcalar = ["#EXTINF:-1"]
    if tvg_id:
        parcalar.append(f'tvg-id="{tvg_id}"')
    if kanal_adi:
        parcalar.append(f'tvg-name="{kanal_adi}"')
    if logo:
        parcalar.append(f'tvg-logo="{logo}"')
    if kategori:
        parcalar.append(f'group-title="{kategori}"')
    return " ".join(parcalar) + f",{kanal_adi}"


def ana() -> int:
    baslangic = time.monotonic()

    # 0. Proxy ön kontrolü
    proxy_aktif, proxy_durum_mesaji = proxy_saglik_kontrolu(config.PROXY_URL)
    aktif_proxy_url = config.PROXY_URL if proxy_aktif else ""
    log(f"Proxy durumu [{config.PROXY_MODU}]: {proxy_durum_mesaji}")

    with oturum_olustur(tekrar_sayisi=1) as oturum:
        id_havuzu: dict[str, list[AkisAdayi]] = {}
        ad_havuzu: dict[str, list[AkisAdayi]] = {}
        ozel_kanallar: list[tuple[str, AkisAdayi]] = []

        def havuza_ekle(kayitlar: list[tuple[str, str, AkisAdayi]], sadece_guvenilen: bool = False) -> None:
            for kok_kucuk, sade_ad, aday in kayitlar:
                if sadece_guvenilen and not guvenilen_domain_mi(aday.url):
                    continue
                if kok_kucuk:
                    id_havuzu.setdefault(kok_kucuk, []).append(aday)
                if sade_ad:
                    ad_havuzu.setdefault(sade_ad, []).append(aday)

        # 1a. ozel.m3u
        ozel_yol = Path(config.OZEL_DOSYA)
        if ozel_yol.exists():
            ozel_kayitlar = m3u_ayristir(ozel_yol.read_text(encoding="utf-8-sig"), "ozel.m3u", ozel_mi=True)
            havuza_ekle(ozel_kayitlar)
            for kok_kucuk, _, aday in ozel_kayitlar:
                if kok_kucuk:
                    ozel_kanallar.append((kok_kucuk, aday))

        # 1b. Önceki turk.m3u (Son Bilinen Sağlam Durum)
        cikti_yol = Path(config.CIKTI_DOSYA)
        if cikti_yol.exists():
            onceki_kayitlar = m3u_ayristir(cikti_yol.read_text(encoding="utf-8-sig"), "onceki-turk.m3u")
            havuza_ekle(onceki_kayitlar)

        # 1c. iptv-org kaynakları (tr, be, nl)
        log("Kaynak listeler indiriliyor...")
        for url in config.IPTV_ORG_KAYNAKLAR:
            dosya_adi = url.rsplit("/", 1)[-1]
            icerik = metin_indir(oturum, url)
            if icerik:
                havuza_ekle(m3u_ayristir(icerik, f"iptv-org/{dosya_adi}"))

        # 1d. Ek kaynaklar (yalnızca güvenilen resmi CDN'ler)
        for url in config.EK_KAYNAKLAR:
            icerik = metin_indir(oturum, url)
            if icerik:
                havuza_ekle(m3u_ayristir(icerik, "ek-kaynak"), sadece_guvenilen=True)

        # 2. Kanal listesi, özel group-title önceliği ve sıralama
        ozel_grup_haritasi: dict[str, str] = {}
        for kok_kucuk, aday in ozel_kanallar:
            gt = group_title_ayikla(aday.baslik)
            if gt:
                ozel_grup_haritasi[kok_kucuk] = gt

        tanimli_kucuk = {kok.lower() for kok, _ in config.KANAL_TANIMLARI}
        is_listesi: list[tuple[str, str]] = [
            (kok, ozel_grup_haritasi.get(kok.lower(), kategori))
            for kok, kategori in config.KANAL_TANIMLARI
        ]
        eklenen_ozeller: set[str] = set()
        for kok_kucuk, aday in ozel_kanallar:
            if kok_kucuk not in tanimli_kucuk and kok_kucuk not in eklenen_ozeller:
                _, orijinal_kok = tvg_id_ayikla(aday.baslik)
                gt = group_title_ayikla(aday.baslik)
                kategori = gt or config.OZEL_KATEGORILER.get(kok_kucuk, "Diğer")
                is_listesi.append((orijinal_kok or kok_kucuk, kategori))
                eklenen_ozeller.add(kok_kucuk)

        # 3. Logolar ve EPG XMLTV kaynakları
        log("Logolar yükleniyor...")
        logolar = logolari_yukle(oturum)
        aktif_epg_urller, epg_haritasi = epg_kaynaklarini_yukle(oturum)
        log(f"EPG durumu: {len(aktif_epg_urller)} kaynak aktif, {len(epg_haritasi)} eşleştirme anahtarı yüklendi.")

    # 4. Aday eşleştirme
    def kanal_adaylarini_bul(kok: str) -> list[AkisAdayi]:
        kok_kucuk = kok.lower()
        adaylar = list(id_havuzu.get(kok_kucuk, []))
        aranacak_adlar = {metin_sadelestir(kok)}
        aranacak_adlar.update(config.KANAL_ES_ANLAMLILAR.get(kok_kucuk, []))
        for a in list(adaylar):
            aranacak_adlar.add(metin_sadelestir(kanal_adi_temizle(a.baslik)))
        for ad in aranacak_adlar:
            if ad:
                adaylar.extend(ad_havuzu.get(ad, []))
        return adaylar

    # 5. Tüm kanalları TEK SEFERDE paralel olarak doğrula
    log(f"{len(is_listesi)} kanal paralel olarak doğrulanıyor...")

    def kanali_isle(eleman: tuple[str, str]) -> dict:
        kok, kategori = eleman
        adaylar = kanal_adaylarini_bul(kok)
        if not adaylar:
            log(f"  [EKSİK] {kok}")
            return {"kok": kok, "kategori": kategori, "durum": "EKSIK", "secilen": None, "adaylar": []}

        with oturum_olustur(tekrar_sayisi=0) as dogrudan_oturum:
            proxy_oturumu = oturum_olustur(aktif_proxy_url, tekrar_sayisi=0) if aktif_proxy_url else None
            try:
                en_iyi, tum_sonuclar = en_iyi_adayi_sec(
                    dogrudan_oturum,
                    adaylar,
                    proxy_oturumu=proxy_oturumu,
                    proxy_modu=config.PROXY_MODU,
                )
            finally:
                if proxy_oturumu is not None:
                    proxy_oturumu.close()

        if en_iyi is None:
            geo_ozel = next((s for s in tum_sonuclar if s.aday.ozel_mi and s.durum == "GEO_BLOCK"), None)
            if geo_ozel is not None:
                log(f"  [GEO]   {kok}")
                return {"kok": kok, "kategori": kategori, "durum": "GEO_KORUNDU", "secilen": geo_ozel, "adaylar": adaylar}

            herhangi_ozel = next((s for s in tum_sonuclar if s.aday.ozel_mi), None)
            if herhangi_ozel is not None:
                log(f"  [ÖZEL]  {kok} ({herhangi_ozel.sebep})")
                return {"kok": kok, "kategori": kategori, "durum": "OZEL_UYARI", "secilen": herhangi_ozel, "adaylar": adaylar}

            geo_genel = next((s for s in tum_sonuclar if s.durum == "GEO_BLOCK"), None)
            if geo_genel is not None:
                log(f"  [GEO]   {kok}")
                return {"kok": kok, "kategori": kategori, "durum": "GEO_KORUNDU", "secilen": geo_genel, "adaylar": adaylar}

            log(f"  [HATA]  {kok}")
            return {"kok": kok, "kategori": kategori, "durum": "CALISMIYOR", "secilen": None, "adaylar": adaylar}

        log(f"  [OK]    {kok} -> puan={en_iyi.puan}, {en_iyi.cozunurluk}, {en_iyi.gecikme_ms}ms")
        return {
            "kok": kok,
            "kategori": kategori,
            "durum": "KORUNDU" if en_iyi.durum == "SKIPPED" else "OK",
            "secilen": en_iyi,
            "adaylar": adaylar,
        }

    with ThreadPoolExecutor(max_workers=max(config.MAKS_ISCI, 16)) as havuz:
        sonuclar = list(havuz.map(kanali_isle, is_listesi))

    # 6. #EXTM3U başlığı (EPG URL'leri dahil) ve rapor
    epg_urller = aktif_epg_urller or config.EPG_KAYNAKLARI
    if epg_urller:
        epg_birlesik = ",".join(epg_urller)
        m3u_baslik = f'#EXTM3U url-tvg="{epg_birlesik}" x-tvg-url="{epg_birlesik}"'
    else:
        m3u_baslik = "#EXTM3U"

    m3u_satirlari = [m3u_baslik]
    rapor_satirlari = [
        "## IPTV2 Liste Güncelleme Raporu",
        "",
        f"- **Proxy ({config.PROXY_MODU}):** {proxy_durum_mesaji}",
        f"- **EPG Kaynakları:** {len(aktif_epg_urller)}/{len(config.EPG_KAYNAKLARI)} aktif",
        f"- **Toplam Süre:** {time.monotonic() - baslangic:.1f} saniye",
        "",
        "| Kanal | Kategori | Durum | EPG | Puan | Çözünürlük | Gecikme | Kaynak / Sunucu |",
        "|---|---|---|---|---:|---|---:|---|",
    ]

    yazilan_sayisi = 0
    epg_eslesen_sayisi = 0
    for kayit in sonuclar:
        kok = kayit["kok"]
        kategori = kayit["kategori"]
        durum = kayit["durum"]
        secilen: KontrolSonucu | None = kayit["secilen"]

        if secilen is None:
            ikon = "⚠️ Eksik" if durum == "EKSIK" else "❌ Çalışmıyor"
            rapor_satirlari.append(f"| {kok} | {kategori} | {ikon} | - | - | - | - | Çalışan akış bulunamadı |")
            continue

        aday = secilen.aday
        ozel_meta = next((a for a in kayit["adaylar"] if a.ozel_mi), aday)
        tam_id, _ = tvg_id_ayikla(ozel_meta.baslik)
        if not tam_id:
            tam_id, _ = tvg_id_ayikla(aday.baslik)

        kanal_adi = kanal_adi_temizle(ozel_meta.baslik) or kanal_adi_temizle(aday.baslik) or kok
        logo = logo_ayikla(ozel_meta.baslik) or logo_ayikla(aday.baslik) or logolar.get(kok.lower(), "")

        if tam_id.endswith(".ev"):
            nihai_tvg_id, epg_eslesti = tam_id, False
        else:
            nihai_tvg_id, epg_eslesti = epg_tvg_id_coz(kok, tam_id, kanal_adi, epg_haritasi)
        if epg_eslesti:
            epg_eslesen_sayisi += 1

        m3u_satirlari.append(extinf_olustur(nihai_tvg_id, kanal_adi, logo, kategori))
        if not secilen.basliksiz_calisti and aday.extvlcopt:
            m3u_satirlari.extend(aday.extvlcopt)
        m3u_satirlari.append(aday.url)
        yazilan_sayisi += 1

        sunucu = urllib.parse.urlparse(aday.url).hostname or aday.kaynak
        if durum == "GEO_KORUNDU":
            etiket = "🌍 Geo-Block (Korundu)"
        elif durum == "OZEL_UYARI":
            etiket = f"⚠️ Özel Korundu ({secilen.sebep})"
        elif durum == "KORUNDU":
            etiket = "🔒 Özel (Korundu)"
        elif secilen.proxy_ile_dogrulandi:
            etiket = "✅ Sağlıklı (Proxy)" if secilen.basliksiz_calisti else "⚠️ Header + Proxy"
        elif not secilen.basliksiz_calisti:
            etiket = "⚠️ Header Gerekli"
        else:
            etiket = "✅ Sağlıklı"

        epg_etiket = f"📺 `{nihai_tvg_id}`" if epg_eslesti else "—"
        rapor_satirlari.append(
            f"| {kanal_adi} | {kategori} | {etiket} | {epg_etiket} | {secilen.puan} | "
            f"{secilen.cozunurluk} | {secilen.gecikme_ms} ms | `{sunucu}` ({aday.kaynak}) |"
        )

    if yazilan_sayisi == 0:
        raise SystemExit("HATA: Hiç çalışan kanal bulunamadı, turk.m3u güncellenmedi.")

    gecici_yol = cikti_yol.with_suffix(".m3u.tmp")
    gecici_yol.write_text("\n".join(m3u_satirlari) + "\n", encoding="utf-8")
    gecici_yol.replace(cikti_yol)

    ozet = "\n".join(rapor_satirlari) + "\n"
    log(
        f"Tamamlandı ({time.monotonic() - baslangic:.1f} sn): "
        f"{yazilan_sayisi}/{len(is_listesi)} kanal yazıldı ({epg_eslesen_sayisi} EPG eşleşti)."
    )

    github_ozet = os.environ.get("GITHUB_STEP_SUMMARY")
    if github_ozet:
        with open(github_ozet, "a", encoding="utf-8") as f:
            f.write(ozet)

    return 0


if __name__ == "__main__":
    raise SystemExit(ana())
