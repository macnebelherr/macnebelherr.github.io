#!/usr/bin/env python3
"""Erzeugt die Ebenen für den Galerie-Kopf „Titel hinter dem Motiv“.

Liest src/data/ebenen.json und legt pro Galerie in public/ebenen/ ab:
  <slug>-hintergrund.jpg  Originalfoto; nur HINTER dem Motiv mit KI-Füllung
                          (damit beim Verschieben der Ebenen kein Doppelbild entsteht)
  <slug>-motiv.webp       Originalfoto mit der Umriss-Maske der KI (durchsichtig außen herum).
                          Alle sichtbaren Bildpunkte sind echte Foto-Pixel.
Bei "motiv": null wird nur das Foto als Hintergrund kopiert.
Bei "maske": "helligkeit" (Motiv auf schwarzem Grund) wird lokal ohne KI freigestellt.

Die KI-Rohdaten (Nano Banana 3 über Replicate, 2K, je 0,05 $) liegen zwischengespeichert in
Privat/Fotosammlung/ebenen-ki/ – vorhandene werden nicht neu bezahlt.

Aufruf (im Projektordner):
  python3 skripte/ebenen-bauen.py              # fehlende Galerien erzeugen
  python3 skripte/ebenen-bauen.py hunde natur  # nur diese Galerien neu zusammensetzen
  python3 skripte/ebenen-bauen.py --neu hunde  # KI-Rohdaten für hunde verwerfen und neu holen (kostet!)
"""
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageStat

PROJEKT = Path(__file__).resolve().parent.parent
DATEN = PROJEKT / "src/data/ebenen.json"
ZIEL = PROJEKT / "public/ebenen"
CACHE = PROJEKT.parent.parent / "Fotosammlung/ebenen-ki"
TOKEN = (Path.home() / ".config/replicate/token").read_text().strip()
MODELL = "google/nano-banana-3"
MAX_BREITE = 2400  # Kopfbild ist höchstens ~1280 CSS-Pixel breit (×2 für Retina)
KOSTEN_CSV = PROJEKT.parent.parent.parent / "werkzeuge/replicate-kosten.csv"
PREIS_2K = 0.0504


# ---------- Replicate ----------------------------------------------------------
def api(*args):
    """curl-Aufruf an die Replicate-API, Antwort als JSON (strict=False: Steuerzeichen erlaubt)."""
    aus = subprocess.run(["curl", "-s", "-H", f"Authorization: Bearer {TOKEN}", *args],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(aus, strict=False)


def ki_bild(foto: Path, prompt: str, durchsichtig: bool, ausgabe: Path, art: str):
    """Ein Bild bei Nano Banana 3 erzeugen (ohne 'Prefer: wait', sondern anlegen + abfragen)."""
    datei = api("-F", f"content=@{foto};type=image/jpeg", "https://api.replicate.com/v1/files")
    eingabe = {"prompt": prompt, "image_input": [datei["urls"]["get"]], "resolution": "2K",
               "transparent_background": durchsichtig, "output_format": "png",
               "aspect_ratio": "match_input_image"}
    p = api("-H", "Content-Type: application/json", "-d", json.dumps({"input": eingabe}),
            f"https://api.replicate.com/v1/models/{MODELL}/predictions")
    if "id" not in p:
        raise RuntimeError(f"Start fehlgeschlagen: {p}")
    for _ in range(100):
        time.sleep(4)
        p = api(f"https://api.replicate.com/v1/predictions/{p['id']}")
        if p["status"] == "succeeded":
            url = p["output"] if isinstance(p["output"], str) else p["output"][0]
            subprocess.run(["curl", "-s", "-o", str(ausgabe), url], check=True)
            sek = (p.get("metrics") or {}).get("predict_time", 0)
            with open(KOSTEN_CSV, "a") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')};nano-banana-3 {art};{sek};{PREIS_2K:.5f}\n")
            return
        if p["status"] in ("failed", "canceled"):
            raise RuntimeError(f"{art}: {p.get('error')}")
    raise RuntimeError(f"{art}: Zeitüberschreitung")


# ---------- Zusammensetzen -----------------------------------------------------
def foto_laden(e):
    foto = Image.open(PROJEKT / "public" / e["quelle"]).convert("RGB")
    if foto.width > MAX_BREITE:
        foto = foto.resize((MAX_BREITE, round(foto.height * MAX_BREITE / foto.width)), Image.LANCZOS)
    return foto


def versatz(foto, roh_motiv):
    """Mittlere Farbabweichung zwischen KI-Freisteller und Original im Motivbereich.
    Über ~35 hat die KI den Bildausschnitt verschoben – dann passt die Maske nicht aufs Foto."""
    ki = Image.open(roh_motiv).convert("RGBA")
    orig = foto.resize(ki.size)
    innen = ki.getchannel("A").point(lambda v: 255 if v > 200 else 0)
    diff = ImageChops.difference(ki.convert("RGB"), orig).convert("L")
    return ImageStat.Stat(diff, mask=innen).mean[0]


def zusammensetzen(slug, e, roh_motiv, roh_leer):
    foto = foto_laden(e)
    abw = versatz(foto, roh_motiv)
    if abw > 35:
        raise RuntimeError(f"KI-Freisteller passt nicht aufs Foto (Abweichung {abw:.0f}) – "
                           f"mit --neu nochmal versuchen oder \"motiv\": null setzen")
    # Maske aus dem KI-Freisteller, auf Fotogröße
    maske = Image.open(roh_motiv).getchannel("A").resize(foto.size, Image.LANCZOS)

    # Motiv-Ebene: echtes Foto + KI-Umriss (Kante minimal weich)
    motiv = foto.copy()
    motiv.putalpha(maske.filter(ImageFilter.GaussianBlur(0.6)))
    motiv.save(ZIEL / f"{slug}-motiv.webp", "WEBP", quality=88, method=6)

    # Hintergrund-Ebene: KI-Füllung nur im (vergrößerten) Motivbereich, sonst Original
    leer = Image.open(roh_leer).convert("RGB").resize(foto.size, Image.LANCZOS)
    rand = max(9, round(foto.width / 80)) | 1
    bereich = maske.point(lambda a: 255 if a > 20 else 0)
    bereich = bereich.filter(ImageFilter.MaxFilter(rand)).filter(ImageFilter.GaussianBlur(rand / 2))
    Image.composite(leer, foto, bereich).save(
        ZIEL / f"{slug}-hintergrund.jpg", "JPEG", quality=86, optimize=True, progressive=True)


def bauen(slug, e, neu):
    if not e.get("motiv"):
        foto_laden(e).save(ZIEL / f"{slug}-hintergrund.jpg", "JPEG", quality=86, optimize=True, progressive=True)
        (ZIEL / f"{slug}-motiv.webp").unlink(missing_ok=True)
        return f"{slug}: nur Hintergrund (kein Motiv)"

    if e.get("maske") == "helligkeit":
        # Motiv auf schwarzem Grund (Kerze): Maske lokal aus der Helligkeit, ohne KI.
        # Der Hintergrund ist dann einfach schwarz – dort gibt es nichts aufzufüllen.
        foto = foto_laden(e)
        maske = foto.convert("L").point(lambda v: min(255, max(0, (v - 12) * 6)))
        maske = maske.filter(ImageFilter.GaussianBlur(1.2))
        motiv = foto.copy(); motiv.putalpha(maske)
        motiv.save(ZIEL / f"{slug}-motiv.webp", "WEBP", quality=88, method=6)
        Image.new("RGB", foto.size, (0, 0, 0)).save(ZIEL / f"{slug}-hintergrund.jpg", "JPEG", quality=86)
        return f"{slug}: fertig (Maske aus Helligkeit, ohne KI)"

    stamm = f"{slug}__{Path(e['quelle']).stem}"          # neues Quellfoto = neue Rohdaten
    roh_motiv, roh_leer = CACHE / f"{stamm}-motiv.png", CACHE / f"{stamm}-leer.png"
    foto = PROJEKT / "public" / e["quelle"]
    gekauft = 0
    if neu or not roh_motiv.exists():
        ki_bild(foto, f"Cut out {e['motiv']} exactly as it is. Remove everything else, including any "
                      f"watermark or signature, to a transparent background. Do not change the subject in any way. "
                      f"Keep the exact same framing, size and position as the input image.",
                True, roh_motiv, f"freisteller {slug}")
        gekauft += 1
    if neu or not roh_leer.exists():
        ki_bild(foto, f"Remove {e['motiv']} completely and fill the space naturally with {e['leer']}, matching "
                      f"light, focus and perspective. Keep everything else exactly the same, including framing "
                      f"and composition.",
                False, roh_leer, f"hintergrund {slug}")
        gekauft += 1
    zusammensetzen(slug, e, roh_motiv, roh_leer)
    return f"{slug}: fertig ({gekauft} KI-Bilder neu)"


def main():
    args = sys.argv[1:]
    neu = "--neu" in args
    auswahl = [a for a in args if not a.startswith("--")]
    daten = {k: v for k, v in json.loads(DATEN.read_text()).items() if not k.startswith("_")}
    ZIEL.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    aufgaben = []
    for slug, e in daten.items():
        if auswahl and slug not in auswahl:
            continue
        if not auswahl and (ZIEL / f"{slug}-hintergrund.jpg").exists():
            continue                                    # schon vorhanden
        aufgaben.append((slug, e))

    def sicher(a):
        try:
            return bauen(*a, neu)
        except Exception as fehler:                     # eine Galerie darf die anderen nicht aufhalten
            return f"{a[0]}: FEHLER – {fehler}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        for ergebnis in pool.map(sicher, aufgaben):
            print(ergebnis, flush=True)
    if not aufgaben:
        print("Nichts zu tun – alle Ebenen vorhanden.")


if __name__ == "__main__":
    main()
