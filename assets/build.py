#!/usr/bin/env python3
"""Builds the README artwork: python3 assets/build.py. PNGs are screenshots of the HTML it prints to --png-dir."""
import html
import os
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
SANS = "-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
DARK = dict(bg="#04171c", ink="#eafcff", mut="#8fb8c0", orange="#ff9d3c", green="#58e08f", blue="#4bb8ff", frame="#4c8f9d",
            inside="#062229", paint="#c8451b", rib="#a93612", light="#dd5a2c", blend="screen", warn="#ffc24a", panel="#082229")
LIGHT = dict(bg="#eef5f5", ink="#08323b", mut="#456870", orange="#e8791a", green="#1f9e58", blue="#1b7fd0", frame="#6f98a0",
             inside="#fbfefe", paint="#d9532a", rib="#bd4119", light="#e96d44", blend="multiply", warn="#a85b00", panel="#eef5f5")
# Closed, scanned from left to right, then the beam rests where the missing items begin.
TIMING = 'keyTimes="0;.18;.8;1" dur="5.2s" calcMode="spline" keySplines="0 0 1 1;.4 0 .4 1;.4 0 .2 1"'


def text(x, y, s, size, fill, weight=400, font=SANS, extra=""):
    return f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" font-weight="{weight}" fill="{fill}" {extra}>{html.escape(s)}</text>'


def document(width, height, label, body, radius=20, bg="none"):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(label)}">'
            f'<rect width="{width}" height="{height}" rx="{radius}" fill="{bg}"/>{body}</svg>\n')


def cylinder(p, x, y, w, h, color):
    r, ry = w / 2, 18
    bands = "".join(f"M{x} {y + h * k / 3:.0f}a{r} {ry} 0 0 0 {w} 0" for k in (1, 2))
    return (f'<g style="mix-blend-mode:{p["blend"]}" fill="{color}" fill-opacity=".45" stroke="{color}" stroke-width="3">'
            f'<path d="M{x} {y}v{h}a{r} {ry} 0 0 0 {w} 0v-{h}"/><ellipse cx="{x + r}" cy="{y}" rx="{r}" ry="{ry}"/><path d="{bands}" fill="none"/></g>')


def fade(at):
    return f'<animate attributeName="opacity" values="0;0;1;1" keyTimes="0;{at};{at + .06:.2f};1" dur="5.2s"/>'


def container(p, y, animated):
    h, right = 286, 1250
    inside = f'<rect x="40" y="{y}" width="1200" height="{h}" rx="8" fill="{p["inside"]}"/>'
    inside += "".join(f'<path d="M{x} {y}v{h}" stroke="{p["frame"]}" stroke-opacity=".25" stroke-width="3"/>' for x in range(70, 1240, 30))
    inside += cylinder(p, 92, y + 62, 330, 186, p["orange"]) + cylinder(p, 350, y + 104, 290, 146, p["blue"])
    inside += (f'<g fill="none" stroke="{p["ink"]}" stroke-width="4.5" stroke-dasharray="12 10"><path d="M824 {y + 52}h116l40 40v164h-156zM940 {y + 52}v40h40"/>'
               f'<path d="M852 {y + 138}h100M852 {y + 172}h100M852 {y + 206}h62"/><rect x="1030" y="{y + 84}" width="172" height="172"/>'
               f'<path d="M1030 {y + 226}l54-62 42 46 28-30 48 50"/></g>')
    skin = f'<rect x="40" y="{y}" width="1200" height="{h}" rx="8" fill="{p["paint"]}"/>'
    for x in range(58, 1090, 36):
        skin += f'<path d="M{x} {y + 14}v{h - 28}" stroke="{p["rib"]}" stroke-width="12"/><path d="M{x + 9} {y + 14}v{h - 28}" stroke="{p["light"]}" stroke-width="4"/>'
    skin += f'<rect x="1104" y="{y + 10}" width="126" height="{h - 20}" fill="{p["rib"]}"/>'
    skin += "".join(f'<path d="M{x} {y + 14}v{h - 28}" stroke="{p["light"]}" stroke-width="7"/><path d="M{x} {y + 158}h26" stroke="#fff" stroke-width="7"/>' for x in (1132, 1184))
    skin += f'<rect x="92" y="{y + 66}" width="560" height="154" fill="{p["paint"]}"/>'
    skin += text(110, y + 146, "shop.dump", 88, "#ffffff", 800, extra='letter-spacing="-3"') + text(114, y + 196, "nightly backup, exit code 0 ✓", 32, "#ffffff", 600)
    skin += f'<rect x="43" y="{y + 3}" width="1194" height="{h - 6}" rx="6" fill="none" stroke="{p["rib"]}" stroke-width="10"/>'
    move = f'<animate attributeName="x" values="40;40;1250;1250" {TIMING}/>' if animated else ""
    beam = f'<animateTransform attributeName="transform" type="translate" values="40 0;40 0;{right} 0;776 0" {TIMING}/>' if animated else ""
    return (f'<clipPath id="closed"><rect x="{right}" y="{y - 4}" width="1200" height="{h + 8}">{move}</rect></clipPath>{inside}'
            f'<rect x="40" y="{y}" width="1200" height="{h}" rx="8" fill="none" stroke="{p["frame"]}" stroke-width="5"/>'
            f'<g clip-path="url(#closed)">{skin}</g>'
            f'<clipPath id="hull"><rect x="40" y="{y}" width="1200" height="{h}"/></clipPath>'
            f'<g clip-path="url(#hull)"><g transform="translate(776 0)"><rect x="-70" y="{y}" width="70" height="{h}" fill="url(#glow)"/>{beam}</g></g>'
            f'<g transform="translate(776 0)">'
            f'<rect x="-3" y="{y - 16}" width="6" height="{h + 32}" rx="3" fill="{p["ink"]}"/>{beam}</g>'
            f'<linearGradient id="glow"><stop stop-color="{p["ink"]}" stop-opacity="0"/><stop offset="1" stop-color="{p["ink"]}" stop-opacity=".28"/></linearGradient>')


def hero(p, animated=True, social=False):
    y = 214 if social else 150
    b = text(38, 124 if social else 92, "Will it restore?", 92 if social else 72, p["ink"], 800, extra='letter-spacing="-3"')
    if social:
        b += text(42, 176, "Tests your backup, then checks it against your code.", 33, p["mut"])
    else:
        b += text(1238, 62, "An X-ray for your backups,", 27, p["mut"], extra='text-anchor="end"') + text(1238, 96, "checked against your code", 27, p["mut"], extra='text-anchor="end"')
    b += container(p, y, animated)
    for x, s, color, weight, at in ((92, "customers, orders: 14,000 rows", p["mut"], 400, .45), (824, "no invoices", p["warn"], 700, .66), (1030, "no uploads", p["warn"], 700, .74)):
        b += f'<g>{text(x, y + 334, s, 25, color, weight)}{fade(at) if animated else ""}</g>'
    if social:
        b += text(40, 604, "will-it-restore", 29, p["ink"], 700, MONO) + text(1240, 604, "Claude Code, Codex, Cursor", 27, p["mut"], extra='text-anchor="end"')
    return document(1280, 640 if social else 516, "Will it restore? A closed container marked exit code 0 is X-rayed: customers and orders are inside, invoices and uploads are missing.",
                    b, 0 if social else 20, p["bg"])


def icon(size=512):
    p = DARK
    b = (f'<path d="M256 88C178 88 122 108 122 138v236c0 30 56 50 134 50z" fill="{p["orange"]}"/>'
         f'<path d="M122 216c0 30 56 50 134 50M122 295c0 30 56 50 134 50" fill="none" stroke="{p["bg"]}" stroke-width="16"/>'
         f'<path d="M280 89c64 5 110 24 110 49v236c0 25-46 44-110 49M390 216c0 25-46 44-110 49M390 295c0 25-46 44-110 49" fill="none" stroke="{p["ink"]}" stroke-width="16" stroke-dasharray="30 22"/>'
         f'<rect x="248" y="48" width="18" height="416" rx="9" fill="{p["ink"]}"/>')
    return document(512, 512, "will-it-restore", b, 0, p["bg"]).replace("<svg ", f'<svg width="{size}" height="{size}" ', 1)


REPORT = [
    ("shop.dump", [
        ("WARN", "schema vs code", "1 of 3 tables in migrations are not in the backup: invoices (002_invoices.sql)"),
        ("PASS", "backup age", "the backup is 0 min old"), ("PASS", "restore", "no errors in postgres:17"), ("PASS", "rows", "2 tables, 14,000 rows"),
        ("PASS", "data freshness", "the newest row is 1 min old (orders)"), ("PASS", "version", "made by 17, restored into 17"),
        ("INFO", "restore time", "restored in 0.1 s on this machine")]),
    ("project", [("WARN", "not covered", "volume uploads (web writes /app/uploads, compose.yaml) has no backup among those checked")]),
]


def report(p):
    b, y = text(36, 52, "$ demo/run.sh", 20, p["mut"], 400, MONO), 52
    for title, rows in REPORT:
        y += 50
        b += text(36, y, title, 22, p["ink"], 700, MONO)
        y += 8
        for status, check, message in rows:
            y += 36
            color = {"WARN": p["warn"], "PASS": p["green"], "INFO": p["mut"]}[status]
            b += text(36, y, status, 20, color, 700, MONO) + text(106, y, check, 20, p["mut"], 400, MONO)
            for i, line in enumerate(textwrap.wrap(message, 62)):
                y += 28 if i else 0
                b += text(300, y, line, 20, color if status == "WARN" else p["ink"], 400, MONO)
    return document(1080, y + 36, "Sample report: the dump restores without errors, but the invoices table and the uploads volume are missing.", b, 16, p["panel"])


def main():
    for name, p in (("dark", DARK), ("light", LIGHT)):
        for kind, make in (("hero", hero), ("report", report)):
            with open(os.path.join(HERE, f"{kind}-{name}.svg"), "w", encoding="utf-8") as f:
                f.write(make(p))
    if len(sys.argv) == 3 and sys.argv[1] == "--png-dir":
        for name, svg in (("icon", icon()), ("social", hero(DARK, False, True))):
            with open(os.path.join(sys.argv[2], name + ".html"), "w", encoding="utf-8") as f:
                f.write(f'<!doctype html><meta charset="utf-8"><style>*{{margin:0}}svg{{display:block}}</style>{svg}')


if __name__ == "__main__":
    main()
