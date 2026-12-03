#!/usr/bin/env python3
"""
SPC outlook KMZ re-styler.

SPC's KMZ files now carry each area's colors only as data fields
("stroke" and "fill") with no KML <Style>, so Google Earth, WSI MAX and
most other viewers draw them white. This script downloads the current
SPC outlook KMZs, adds a real KML style to every area using SPC's own
colors, and writes styled copies (same file names) to an output folder.

Usage:
    python3 spc_kmz_restyle.py [output_folder]

Run it on a schedule (for example every 30 minutes) to keep the styled
copies current. Only Python's standard library is used.
"""
import io
import os
import re
import sys
import zipfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

BASE = "https://www.spc.noaa.gov/products/outlook/"
FILES = [  # Days 4-8 only
    "day4otlk_prob", "day5otlk_prob", "day6otlk_prob", "day7otlk_prob", "day8otlk_prob",
]

FILL_OPACITY = 0.75   # 0 = clear, 1 = solid. SPC's old KMZs used about 0.75.
LINE_WIDTH = 2        # outline width
CIG_LINE_WIDTH = 2    # conditional-intensity areas: outline only (KML can't hatch)

KML_NS = "http://www.opengis.net/kml/2.2"
NS = {"k": KML_NS}
ET.register_namespace("", KML_NS)

PRODUCT_NAMES = {
    "cat": "Categorical", "torn": "Tornado", "wind": "Wind",
    "hail": "Hail", "prob": "Severe",
}


def kml_color(hex_rgb, alpha):
    """'#RRGGBB' -> KML 'aabbggrr'."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        return None
    rr, gg, bb = h[0:2], h[2:4], h[4:6]
    return ("%02x%s%s%s" % (int(round(alpha * 255)), bb, gg, rr)).lower()


def fmt_time(stamp):
    """'202612031000' -> '1000Z Dec 3'."""
    try:
        t = datetime.strptime(stamp, "%Y%m%d%H%M")
        return t.strftime("%H%MZ %b ") + str(t.day)
    except (TypeError, ValueError):
        return stamp or "?"


def k(tag):
    return "{%s}%s" % (KML_NS, tag)


def restyle(kml_bytes, product):
    root = ET.fromstring(kml_bytes)
    doc = root.find("k:Document", NS)
    placemarks = doc.findall("k:Placemark", NS)

    issue = valid = expire = None
    styled = []
    for pm in placemarks:
        data = {d.get("name"): (d.findtext("k:value", default="", namespaces=NS) or "")
                for d in pm.findall("k:ExtendedData/k:Data", NS)}
        issue = issue or data.get("ISSUE")
        valid = valid or data.get("VALID")
        expire = expire or data.get("EXPIRE")

        label = data.get("LABEL", "")
        name = data.get("LABEL2") or label
        is_cig = label.upper().startswith("CIG")

        # Rebuild the placemark children in KML schema order:
        # name, Style, ExtendedData, geometry.
        ext = pm.find("k:ExtendedData", NS)
        geoms = [c for c in list(pm) if c.tag not in (k("ExtendedData"), k("name"), k("Style"))]
        for c in list(pm):
            pm.remove(c)

        if name:
            ET.SubElement(pm, k("name")).text = name
        ET.SubElement(pm, k("visibility")).text = "1"  # MAX: keep the layer ticked

        stroke = kml_color(data.get("stroke", ""), 1.0)
        fill = kml_color(data.get("fill", ""), FILL_OPACITY)
        if stroke or fill:
            st = ET.SubElement(pm, k("Style"))
            ls = ET.SubElement(st, k("LineStyle"))
            ET.SubElement(ls, k("color")).text = stroke or "ff000000"
            ET.SubElement(ls, k("width")).text = str(CIG_LINE_WIDTH if is_cig else LINE_WIDTH)
            ps = ET.SubElement(st, k("PolyStyle"))
            if is_cig or not fill:
                ET.SubElement(ps, k("fill")).text = "0"
            else:
                ET.SubElement(ps, k("color")).text = fill
                ET.SubElement(ps, k("fill")).text = "1"
            ET.SubElement(ps, k("outline")).text = "1"

        if ext is not None:
            pm.append(ext)
        for g in geoms:
            pm.append(g)

        try:
            dn = float(data.get("DN") or 0)
        except ValueError:
            dn = 0
        styled.append((1 if is_cig else 0, dn, pm))

    # Lowest risk first, highest risk and CIG outlines drawn last (on top).
    for _, _, pm in styled:
        doc.remove(pm)
    day = product.split("otlk")[0].replace("day", "Day ")
    kind = PRODUCT_NAMES.get(product.split("_")[-1], "")
    ET.SubElement(doc, k("name")).text = "SPC %s %s Outlook" % (day, kind)
    ET.SubElement(doc, k("description")).text = "Issued %s - valid %s to %s" % (
        fmt_time(issue), fmt_time(valid), fmt_time(expire))
    ET.SubElement(doc, k("visibility")).text = "1"
    # name, visibility, description must come before the placemarks
    for el in (doc.find("k:description", NS), doc.find("k:visibility", NS), doc.find("k:name", NS)):
        doc.remove(el)
        doc.insert(0, el)
    for _, _, pm in sorted(styled, key=lambda x: (x[0], x[1])):
        doc.append(pm)

    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"), issue


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "spc-kmz-restyle/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "SPC_styled"
    os.makedirs(out_dir, exist_ok=True)
    ok = 0
    for product in FILES:
        try:
            raw = fetch(BASE + product + ".kmz")
            src = zipfile.ZipFile(io.BytesIO(raw))
            kml_name = next(n for n in src.namelist() if n.lower().endswith(".kml"))
            kml = src.read(kml_name)
            if b"<Style" in kml or b'<Data name="fill">' not in kml:
                # Not SPC's unstyled format: their file already carries its
                # own colors (their older format, back since the 2130Z 3 Dec
                # issuance), or has no areas at all. Keep SPC's content, but
                # SPC marks its folder and areas hidden (<visibility>0), which
                # makes MAX untick the layer on every update - switch them on.
                new_kml = kml.replace(b"<visibility>0</visibility>",
                                      b"<visibility>1</visibility>")
                m = re.search(rb'name="ISSUE">(?:<value>)?(\d{12})', kml)
                issue = m.group(1).decode() if m else None
            else:
                new_kml, issue = restyle(kml, product)
            # Stamp the zip entry with SPC's issue time so an unchanged
            # outlook produces a byte-identical file (no needless updates).
            try:
                stamp = datetime.strptime(issue, "%Y%m%d%H%M").timetuple()[:6]
            except (TypeError, ValueError):
                stamp = (2000, 1, 1, 0, 0, 0)
            info = zipfile.ZipInfo(kml_name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            tmp = os.path.join(out_dir, product + ".kmz.tmp")
            with zipfile.ZipFile(tmp, "w") as z:
                z.writestr(info, new_kml)
            os.replace(tmp, os.path.join(out_dir, product + ".kmz"))  # swap in whole
            ok += 1
        except Exception as e:  # keep the last good copy if one file fails
            print("%s: %s" % (product, e), file=sys.stderr)
    print("%s  styled %d of %d files -> %s" % (
        datetime.now().strftime("%Y-%m-%d %H:%M"), ok, len(FILES), os.path.abspath(out_dir)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
