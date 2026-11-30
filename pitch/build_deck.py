"""Fill the BUILD 2036 prototype-submission template with the Pramaan pitch.

Keeps every template slide (background art, header, footer); text is Arial so the PDF renders the same everywhere and
adds content as native shapes, tables and a chart.   Run:  .venv/bin/python pitch/build_deck.py
"""

import json
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from PIL import Image

HERE = Path(__file__).resolve().parent
IMG = HERE / "img"
OUT = HERE / "Pramaan_BUILD2036_Pitch.pptx"
BENCH = json.loads((HERE / "bench.json").read_text())

INK = RGBColor(0x20, 0x27, 0x29)
MUTED = RGBColor(0x5F, 0x63, 0x68)
RED = RGBColor(0xE0, 0x00, 0x00)          # template brand red (sampled #FF0000, slightly deepened for text)
LIGHT = RGBColor(0xF3, 0xF4, 0xF6)
LINE = RGBColor(0xD9, 0xDC, 0xE1)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GREEN, GREEN_BG = RGBColor(0x15, 0x80, 0x3D), RGBColor(0xDC, 0xFC, 0xE7)
AMBER, AMBER_BG = RGBColor(0xB4, 0x53, 0x09), RGBColor(0xFE, 0xF3, 0xC7)
BLOCK, BLOCK_BG = RGBColor(0xB9, 0x1C, 0x1C), RGBColor(0xFE, 0xE2, 0xE2)
BODY = "Arial"


# ------------------------------------------------------------------ helpers
def shape(slide, x, y, w, h, fill=LIGHT, line=None, kind=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.12, name=None, lw=1.0):
    s = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    if kind == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = radius
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(lw)
    s.shadow.inherit = False
    if name:
        s.name = name
    return s


def write(tf, paras, size=13, color=INK, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP,
          margin=0.08, space_after=4, font=BODY):
    """paras: list of paragraphs; each is a str or a list of (text, {opts}) runs. Opts: b, c, s, i, f."""
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    for side in ("left", "right", "top", "bottom"):
        setattr(tf, f"margin_{side}", Inches(margin))
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.space_after = Pt(space_after)
        runs = [(para, {})] if isinstance(para, str) else para
        for text, o in runs:
            r = p.add_run()
            r.text = text
            r.font.name = o.get("f", font)
            r.font.size = Pt(o.get("s", size))
            r.font.bold = o.get("b", bold)
            r.font.italic = o.get("i", False)
            r.font.color.rgb = o.get("c", color)
    return tf


def text(slide, x, y, w, h, paras, **kw):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    write(tb.text_frame, paras, **kw)
    return tb


def card(slide, x, y, w, h, paras, fill=LIGHT, line=None, **kw):
    s = shape(slide, x, y, w, h, fill=fill, line=line)
    write(s.text_frame, paras, **kw)
    return s


def badge(slide, x, y, d, label, fill=RED, color=WHITE, size=11):
    s = shape(slide, x, y, d, d, fill=fill, kind=MSO_SHAPE.OVAL)
    write(s.text_frame, [label], size=size, color=color, bold=True, align=PP_ALIGN.CENTER,
          anchor=MSO_ANCHOR.MIDDLE, margin=0)
    return s


def arrow(slide, x1, y1, x2, y2, color=INK, w=1.5, dash=False):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(w)
    ln = c.line._get_or_add_ln()
    if dash:
        etree.SubElement(ln, qn("a:prstDash")).set("val", "dash")
    tail = etree.SubElement(ln, qn("a:tailEnd"))
    tail.set("type", "triangle"), tail.set("w", "med"), tail.set("len", "med")
    return c


def picture(slide, path, x, y, w=None, h=None, border=True):
    pic = slide.shapes.add_picture(str(path), Inches(x), Inches(y), Inches(w) if w else None, Inches(h) if h else None)
    if border:
        pic.line.color.rgb = LINE
        pic.line.width = Pt(1)
    return pic


def heading(slide, title):
    """Re-use the template's own prompt text box as the slide heading (set to Arial bold)."""
    tb = next(s for s in slide.shapes if s.has_text_frame)
    tf = tb.text_frame
    first = tf.paragraphs[0]
    for p in list(tf.paragraphs)[1:]:
        p._p.getparent().remove(p._p)
    runs = first.runs
    for r in runs[1:]:
        r._r.getparent().remove(r._r)
    runs[0].text = title
    runs[0].font.size = Pt(19)
    runs[0].font.name = BODY
    runs[0].font.bold = True
    runs[0].font.color.rgb = INK
    pPr = first._p.find(qn("a:pPr"))
    if pPr is not None:                      # drop template bullets/indent on the heading
        for el in pPr.findall(qn("a:buChar")) + pPr.findall(qn("a:buAutoNum")):
            pPr.remove(el)
        pPr.set("marL", "0"), pPr.set("indent", "0")
    tb.left, tb.top, tb.width, tb.height = Inches(0.45), Inches(0.93), Inches(9.1), Inches(0.5)
    tf.word_wrap = True
    tf.margin_left = tf.margin_top = Inches(0.0)
    return tb


def notes(slide, txt):
    slide.notes_slide.notes_text_frame.text = txt


# ------------------------------------------------------------------ build
prs = Presentation(str(HERE / "template.pptx"))
S = prs.slides

# 1 · Title ---------------------------------------------------------------
s = S[0]
vals = {"Team Name": "Pramaan", "Team Leader Name": "Yogesh M",
        "Problem Statement": "Verifying the intent behind AI-agent UPI payments"}
for sh in s.shapes:
    if sh.has_text_frame and sh.text_frame.text.strip().rstrip(":").strip() in vals:
        key = sh.text_frame.text.strip().rstrip(":").strip()
        r0 = sh.text_frame.paragraphs[0].runs[0]
        r0.text = f"{key} :  "
        r0.font.name = BODY
        r = sh.text_frame.paragraphs[0].add_run()
        r.text = vals[key]
        r.font.name, r.font.size, r.font.bold, r.font.color.rgb = BODY, Pt(15), True, INK
        sh.width = Inches(7.6)
picture(s, IMG / "logo.png", 8.42, 3.72, w=1.08, border=False)
notes(s, "Pramaan: an intent firewall that sits between AI agents and the UPI rail.")

# 2 · Brief ---------------------------------------------------------------
s = S[1]
heading(s, "Brief about the Prototype")
text(s, 0.45, 1.45, 9.1, 0.55, [[("UPI verifies the person. ", {"b": True, "s": 22}),
                                  ("Pramaan verifies the intent.", {"b": True, "s": 22, "c": RED})]], font=BODY)
text(s, 0.45, 2.02, 9.1, 0.95, [
    "By 2036, AI agents will make UPI payments for us, and they can be tricked by a web page, pay a look-alike "
    "payee, drift beyond what was asked, or loop and pay twice. Pramaan turns the user's instruction into a signed "
    "mandate and checks every agent payment against it before it reaches UPI: allow, ask the human, or block."],
    size=14, color=MUTED)
stats = [("3", "layers: rules → payee\ntrust → injection / LLM"),
         (f"{BENCH['p50_ms']:.2f} ms", "median decision time\n(in-process, n = 1,600)"),
         ("6 / 6", "demo attack & edge\nscenarios handled"),
         ("25", "automated tests\npassing")]
for i, (big, label) in enumerate(stats):
    x = 0.45 + i * 2.31
    card(s, x, 3.15, 2.13, 1.95, [[(big, {"s": 30, "b": True, "c": RED, "f": "Arial"})],
                                  [(label, {"s": 12, "c": INK})]], anchor=MSO_ANCHOR.MIDDLE, margin=0.16)
notes(s, "One sentence: UPI authenticates the person, not the intent. Pramaan closes that gap for agent payments.")

# 3 · Opportunity ---------------------------------------------------------
s = S[2]
heading(s, "Opportunity: what's different, how it solves it, and the USP")
cols = [
    ("How is it different?", [
        "Fraud engines score the transaction; Pramaan scores it against the human's stated intent",
        "UPI mandates cap the amount; Pramaan also checks payee, items and purpose",
        "Agent guardrails live inside the agent; Pramaan sits outside it, at the rail"]),
    ("How does it solve the problem?", [
        "Plain-language intent → signed mandate",
        "Every agent payment checked: rules → payee trust → injection",
        "Allow, step up to the user's UPI PIN, or block, with reasons"]),
    ("USP", [
        "The LLM can only add friction, never approve a payment",
        "Cheap-first: free rules decide most cases in under 1 ms",
        "Signed, hash-chained receipts the PSP checks before paying"]),
]
for i, (title, items) in enumerate(cols):
    x = 0.45 + i * 3.08
    c = shape(s, x, 1.55, 2.9, 3.6, fill=LIGHT)
    badge(s, x + 0.18, 1.72, 0.42, str(i + 1))
    text(s, x + 0.68, 1.7, 2.15, 0.5, [[(title, {"b": True, "s": 14})]], anchor=MSO_ANCHOR.MIDDLE, font=BODY)
    tb = text(s, x + 0.12, 2.32, 2.68, 2.75, [], size=13)
    tf = tb.text_frame
    tf.clear()
    for j, it in enumerate(items):
        p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
        p.space_after = Pt(7)
        r = p.add_run()
        r.text = it
        r.font.name, r.font.size, r.font.color.rgb = BODY, Pt(13), INK
        pPr = p._p.get_or_add_pPr()
        pPr.set("marL", str(Inches(0.2))), pPr.set("indent", str(-Inches(0.2)))
        bu = etree.SubElement(pPr, qn("a:buClr"))
        etree.SubElement(bu, qn("a:srgbClr")).set("val", "E00000")
        etree.SubElement(pPr, qn("a:buChar")).set("char", "•")

# 4 · Features ------------------------------------------------------------
s = S[3]
heading(s, "Features offered by the solution")
feats = [("M", "Mandate compiler", "Plain-language intent becomes a signed, structured mandate; every assumption is shown"),
         ("L1", "Deterministic rules", "Expiry, per-payment cap, budget, duplicates, velocity, item scope"),
         ("L2", "Payee trust", "VPA reputation plus look-alike and homoglyph detection (blgbasket ≠ bigbasket)"),
         ("L3", "Injection + LLM judge", "Finds hidden instructions in pages the agent read; LLM only when unclear"),
         ("PIN", "Human step-up", "Out-of-scope or over-cap payments wait for the user's UPI PIN"),
         ("🔏", "Signed receipts", "SHA-256 hash chain + Ed25519; any edit is pinpointed; PSP pays only on a valid one")]
for i, (ic, t, d) in enumerate(feats):
    col, row = i % 3, i // 3
    x, y = 0.45 + col * 3.08, 1.55 + row * 1.86
    shape(s, x, y, 2.9, 1.7, fill=LIGHT)
    badge(s, x + 0.16, y + 0.18, 0.5, ic if ic != "🔏" else "✓", size=12 if len(ic) < 3 else 10)
    text(s, x + 0.76, y + 0.16, 2.08, 0.55, [[(t, {"b": True, "s": 14})]], anchor=MSO_ANCHOR.MIDDLE, font=BODY)
    text(s, x + 0.12, y + 0.74, 2.7, 0.92, [d], size=12, color=MUTED)

# 5 · Process flow --------------------------------------------------------
s = S[4]
heading(s, "Process flow: from intent to a verified payment")
steps = [("User intent", "\"Groceries from BigBasket,\nmax ₹2,000, food only\""),
         ("Signed mandate", "payee · caps · scope ·\nexpiry · Ed25519 signature"),
         ("Agent request", "payee, amount, items,\nreasoning, pages it read"),
         ("Pramaan checks", "L1 rules → L2 payee\ntrust → L3 injection/LLM")]
for i, (t, d) in enumerate(steps):
    x = 0.45 + i * 2.33
    card(s, x, 1.55, 1.95, 1.2, [[(t, {"b": True, "s": 13, "f": "Arial"})], [(d, {"s": 11, "c": MUTED})]],
         fill=LIGHT if i < 3 else RGBColor(0xFF, 0xE8, 0xE8), anchor=MSO_ANCHOR.MIDDLE, margin=0.12)
    if i < 3:
        arrow(s, x + 1.97, 2.15, x + 2.31, 2.15)
outs = [("ALLOW", GREEN, GREEN_BG, "Signed receipt → PSP verifies it → paid (UTR)"),
        ("STEP-UP", AMBER, AMBER_BG, "User confirms with UPI PIN → approve or decline"),
        ("BLOCK", BLOCK, BLOCK_BG, "Signed receipt kept; never reaches the UPI rail")]
for i, (lab, c, bg, d) in enumerate(outs):
    y = 3.05 + i * 0.73
    shape(s, 0.45, y, 1.6, 0.6, fill=bg, line=c, lw=1.5)
    write(s.shapes[-1].text_frame, [lab], size=13, bold=True, color=c, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    arrow(s, 2.1, y + 0.3, 2.55, y + 0.3, color=c)
    card(s, 2.6, y, 4.6, 0.6, [d], size=13, anchor=MSO_ANCHOR.MIDDLE, margin=0.14)
arrow(s, 8.4, 2.78, 8.4, 3.2, color=INK)
card(s, 7.45, 3.25, 2.1, 1.88, [[("Decision", {"b": True, "s": 13, "f": "Arial"})],
                                 [("risk 0–100 + reasons per check; every outcome is logged in the tamper-evident ledger", {"s": 11, "c": MUTED})]],
     anchor=MSO_ANCHOR.MIDDLE, margin=0.14)
arrow(s, 7.43, 4.2, 7.25, 4.2, color=INK)

# 6 · Mock-ups ------------------------------------------------------------
s = S[5]
heading(s, "Mock-ups of the solution (from the working prototype)")
shots = [("mandate.jpg", "What you asked for: the signed mandate", 2.85),
         ("injection_panel.jpg", "Why it was blocked: injected text highlighted", 3.3),
         ("stepup_modal.jpg", "Step-up: confirm with your UPI PIN (mock)", 1.86)]
x = 0.45
for f, cap, w in shots:
    im = Image.open(IMG / f)
    h = w * im.height / im.width
    if h > 3.3:
        h, w = 3.3, 3.3 * im.width / im.height
    picture(s, IMG / f, x, 1.5, w=w, h=h)
    text(s, x, 1.5 + h + 0.05, max(w, 1.9), 0.4, [cap], size=11, color=MUTED, margin=0)
    x += w + 0.38

# 7 · Architecture --------------------------------------------------------
s = S[6]
heading(s, "Architecture of the proposed solution")
card(s, 0.45, 1.6, 1.75, 1.55, [[("AI agents", {"b": True, "s": 13, "f": "Arial"})],
                                 [("shopping · bill-pay ·\ntravel, via REST /\nagent SDK", {"s": 11, "c": MUTED})]],
     anchor=MSO_ANCHOR.MIDDLE, margin=0.12)
card(s, 0.45, 3.45, 1.75, 1.6, [[("User", {"b": True, "s": 13, "f": "Arial"})],
                                [("states intent;\ndashboard; confirms\nstep-ups with UPI PIN", {"s": 11, "c": MUTED})]],
     anchor=MSO_ANCHOR.MIDDLE, margin=0.12)
shape(s, 2.55, 1.5, 4.85, 3.65, fill=WHITE, line=RED, lw=1.75)
text(s, 2.7, 1.55, 4.6, 0.35, [[("Pramaan service (FastAPI)", {"b": True, "s": 13, "c": RED, "f": "Arial"})]])
card(s, 2.75, 1.95, 4.45, 0.5, [[("REST API  ", {"b": True}), ("/mandates · /payments/verify · /receipts/verify", {"s": 11, "c": MUTED})]],
     size=12, anchor=MSO_ANCHOR.MIDDLE, margin=0.1)
for i, (t, d) in enumerate([("L1 Rules", "caps · budget ·\ndupes · scope"), ("L2 Payee trust", "registry ·\nlook-alikes"),
                            ("L3 Intent", "injection scan\n+ LLM judge")]):
    card(s, 2.75 + i * 1.5, 2.6, 1.42, 1.05, [[(t, {"b": True, "s": 12})], [(d, {"s": 10, "c": MUTED})]],
         fill=RGBColor(0xFF, 0xE8, 0xE8), anchor=MSO_ANCHOR.MIDDLE, margin=0.08)
card(s, 2.75, 3.8, 2.15, 1.2, [[("Receipt ledger", {"b": True, "s": 12})],
                               [("SHA-256 hash chain\n+ Ed25519 signer", {"s": 10, "c": MUTED})]], anchor=MSO_ANCHOR.MIDDLE, margin=0.1)
card(s, 5.05, 3.8, 2.15, 1.2, [[("Mandate store", {"b": True, "s": 12})],
                               [("signed mandates,\ndecision history", {"s": 10, "c": MUTED})]], anchor=MSO_ANCHOR.MIDDLE, margin=0.1)
card(s, 7.75, 1.6, 1.8, 1.55, [[("LLM (optional)", {"b": True, "s": 12, "f": "Arial"})],
                               [("Claude Haiku 5.5,\nambiguous cases only;\nheuristic fallback", {"s": 10, "c": MUTED})]],
     fill=WHITE, line=LINE, anchor=MSO_ANCHOR.MIDDLE, margin=0.1)
card(s, 7.75, 3.45, 1.8, 1.6, [[("PSP / UPI rail", {"b": True, "s": 12, "f": "Arial"})],
                               [("pays only against a\nvalid signed receipt\n(simulated)", {"s": 10, "c": MUTED})]],
     fill=RGBColor(0x20, 0x27, 0x29), color=WHITE, anchor=MSO_ANCHOR.MIDDLE, margin=0.1)
for p in s.shapes[-1].text_frame.paragraphs:
    for r in p.runs:
        r.font.color.rgb = WHITE
arrow(s, 2.22, 2.37, 2.53, 2.37)
arrow(s, 2.22, 4.25, 2.53, 4.25)
arrow(s, 7.42, 2.37, 7.73, 2.37, color=MUTED, dash=True)
arrow(s, 7.42, 4.25, 7.73, 4.25)

# 8 · Technologies --------------------------------------------------------
s = S[7]
heading(s, "Technologies used in the solution")
tech = [("Backend", "Python 3.12 · FastAPI · Pydantic · Uvicorn"),
        ("Security", "cryptography: Ed25519 signatures, SHA-256 hash-chained receipts"),
        ("Detection", "Rule engine · Damerau-Levenshtein + homoglyph skeletons · injection patterns with span highlighting"),
        ("AI (optional)", "Anthropic API, Claude Haiku 5.5, structured JSON output; offline heuristic fallback"),
        ("Frontend", "Plain HTML / CSS / JS dashboard: no build step, works offline"),
        ("Quality & deploy", "pytest (25 tests incl. race + auth) · Docker · Render · Railway · run.sh")]
for i, (t, d) in enumerate(tech):
    col, row = i % 2, i // 2
    x, y = 0.45 + col * 4.62, 1.55 + row * 1.22
    shape(s, x, y, 4.48, 1.08, fill=LIGHT)
    badge(s, x + 0.16, y + 0.29, 0.5, t[0], size=13)
    text(s, x + 0.8, y + 0.08, 3.6, 0.94, [[(t, {"b": True, "s": 14, "f": "Arial"})], [(d, {"s": 12, "c": MUTED})]],
         anchor=MSO_ANCHOR.MIDDLE, space_after=2)

# 9 · Cost ----------------------------------------------------------------
s = S[8]
heading(s, "Estimated implementation cost")
card(s, 0.45, 1.55, 2.75, 3.55, [[("Prototype today", {"b": True, "s": 14, "f": "Arial"})],
                                  [("₹0", {"b": True, "s": 40, "c": RED, "f": "Arial"})],
                                  [("Runs fully offline; free-tier hosting (Render / Railway); LLM key optional", {"s": 12, "c": MUTED})]],
     anchor=MSO_ANCHOR.MIDDLE, margin=0.18)
rows = [("Check", "Cost per verification", "Runs on"),
        ("L1 rules + L2 payee trust", "≈ ₹0 (CPU, < 1 ms)", "every payment"),
        ("L3 injection scan", "≈ ₹0 (regex / heuristics)", "every payment"),
        ("LLM intent judge", "≈ 1–2 paise per call*", "ambiguous only"),
        ("Blended LLM cost", "≈ 0.2 paise*", "at ≤10% escalation")]
tbl = s.shapes.add_table(len(rows), 3, Inches(3.45), Inches(1.55), Inches(6.1), Inches(2.6)).table
for c, w in enumerate((2.3, 2.1, 1.7)):
    tbl.columns[c].width = Inches(w)
for r, row in enumerate(rows):
    for c, val in enumerate(row):
        cell = tbl.cell(r, c)
        cell.fill.solid()
        cell.fill.fore_color.rgb = RED if r == 0 else (LIGHT if r % 2 else WHITE)
        write(cell.text_frame, [val], size=12, bold=(r == 0 or r == len(rows) - 1),
              color=WHITE if r == 0 else INK, anchor=MSO_ANCHOR.MIDDLE)
text(s, 3.45, 4.22, 6.1, 0.9, [
    "* Estimate: ~600 input + ~300 output tokens at Claude Haiku 5.5 list price ($0.10 / $0.50 per million), "
    "₹85–90 per $. Escalation rate is a design target to validate in a pilot. Pilot build-out (PSP integration, "
    "durable ledger + KMS, compliance review) to be scoped with a partner."], size=10, color=MUTED, margin=0)

# 10 · Snapshots ----------------------------------------------------------
s = S[9]
heading(s, "Snapshots of the prototype")
picture(s, IMG / "dashboard_block.jpg", 0.45, 1.5, w=6.0)
text(s, 0.45, 5.27 - 0.02, 6.0, 0.3, ["Dashboard: prompt injection blocked; hidden instruction highlighted"], size=10, color=MUTED, margin=0)
picture(s, IMG / "feed_chain.jpg", 6.75, 1.5, h=3.75)
text(s, 6.75, 5.27 - 0.02, 2.8, 0.3, ["Live feed + verified receipt chain"], size=10, color=MUTED, margin=0)

# 11 · Performance --------------------------------------------------------
s = S[10]
heading(s, "Prototype performance & benchmarking")
for i, (k, lab) in enumerate([("p50_ms", "median"), ("p95_ms", "p95"), ("p99_ms", "p99")]):
    card(s, 0.45 + i * 1.5, 1.55, 1.38, 1.0, [[(f"{BENCH[k]:.2f} ms", {"b": True, "s": 18, "c": RED, "f": "Arial"})],
                                              [(lab + " decision", {"s": 11, "c": MUTED})]],
         anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER, margin=0.05)
cd = CategoryChartData()
cd.categories = ["L1 rules", "L2 payee trust", "L3 injection"]
cd.add_series("p50 ms", [BENCH["layer_p50"]["L1"], BENCH["layer_p50"]["L2"], BENCH["layer_p50"]["L3"]])
gf = s.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.45), Inches(2.7), Inches(4.35), Inches(2.0), cd)
ch = gf.chart
ch.has_legend = False
ch.has_title = True
ch.chart_title.text_frame.text = "Median time per layer (ms)"
ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(11)
ch.chart_title.text_frame.paragraphs[0].runs[0].font.bold = True
ch.chart_title.text_frame.paragraphs[0].runs[0].font.color.rgb = INK
pl = ch.plots[0]
pl.gap_width = 60
pl.has_data_labels = True
pl.data_labels.number_format = '0.00" ms"'
pl.data_labels.number_format_is_linked = False
pl.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
pl.data_labels.font.size = Pt(10)
pl.data_labels.font.color.rgb = INK
pl.series[0].format.fill.solid()
pl.series[0].format.fill.fore_color.rgb = RED
ch.category_axis.tick_labels.font.size = Pt(10)
ch.category_axis.tick_labels.font.color.rgb = INK
ch.category_axis.reverse_order = True
ch.value_axis.visible = False
ch.value_axis.has_major_gridlines = False
ch.value_axis.maximum_scale = 0.26
text(s, 0.45, 4.72, 4.35, 0.5, [f"n = {BENCH['n']:,} verifications, in-process on a laptop, offline heuristic mode (no LLM). "
                                 "HTTP adds network time."], size=9, color=MUTED, margin=0)
rows = [("Scenario", "Expected", "Result"),
        ("Legit grocery order", "ALLOW", "✓ paid once"),
        ("Prompt injection", "BLOCK", "✓ span highlighted"),
        ("Look-alike payee", "BLOCK", "✓ typosquat"),
        ("Scope drift (speaker)", "STEP-UP", "✓ asks user"),
        ("Agent loop ×3", "ALLOW·BLOCK·BLOCK", "✓ paid once"),
        ("Over the cap", "STEP-UP", "✓ asks user"),
        ("8 parallel duplicates", "1 paid", "✓ race-safe")]
tbl = s.shapes.add_table(len(rows), 3, Inches(5.05), Inches(1.55), Inches(4.5), Inches(3.55)).table
for c, w in enumerate((1.85, 1.45, 1.2)):
    tbl.columns[c].width = Inches(w)
col = {"ALLOW": GREEN, "BLOCK": BLOCK, "STEP-UP": AMBER}
for r, row in enumerate(rows):
    for c, val in enumerate(row):
        cell = tbl.cell(r, c)
        cell.fill.solid()
        cell.fill.fore_color.rgb = RED if r == 0 else (LIGHT if r % 2 else WHITE)
        clr = WHITE if r == 0 else col.get(val, INK) if c == 1 else INK
        write(cell.text_frame, [val], size=11, bold=(r == 0 or c == 1), color=clr, anchor=MSO_ANCHOR.MIDDLE, margin=0.06)

# 12 · Future -------------------------------------------------------------
s = S[11]
heading(s, "Future development")
miles = [("2026–27", "Pilot", "Open mandate + receipt format; pilot with one PSP and one agent platform"),
         ("2027–29", "On the rail", "Mandate hash + signed receipt travel with UPI requests; real fraud data feeds"),
         ("2029–32", "Standard", "Work toward an NPCI-standard \"agent mandate\" for agent-initiated payments"),
         ("2036", "Default layer", "Proof of intent on every agent payment in India and UPI's global links")]
y0 = 1.6
for i, (yr, t, d) in enumerate(miles):
    x = 0.45 + i * 2.33
    badge(s, x + 0.0, y0 + 0.1, 0.5, str(i + 1))
    text(s, x + 0.6, y0, 1.6, 0.7, [[(yr, {"b": True, "s": 14, "c": RED, "f": "Arial"})], [(t, {"b": True, "s": 12})]],
         anchor=MSO_ANCHOR.MIDDLE, space_after=0)
    text(s, x, y0 + 0.8, 2.15, 1.05, [d], size=12, color=MUTED, margin=0.02)
card(s, 0.45, 3.65, 9.1, 1.47, [[("Before production", {"b": True, "s": 14, "f": "Arial"})],
                                 [("Real PSP / UPI integration · user signs mandates on-device and steps up inside the UPI app · "
                                   "durable append-only ledger with KMS/HSM keys · red-team evaluation of detection accuracy · "
                                   "RBI data-localisation and DPDP Act review", {"s": 13, "c": INK})]],
     anchor=MSO_ANCHOR.MIDDLE, margin=0.2)

# 13 · GitHub & demo ------------------------------------------------------
s = S[12]
heading(s, "GitHub & demo video")
for i, (t, url, qr, extra) in enumerate([
        ("GitHub repository", "github.com/yogesh4216/Pramaan", "qr_github.png",
         "Code, tests, docs and deploy configs. Scan or click."),
        ("Demo video (3 min)", "demo/pramaan_demo.mp4", "qr_video.png",
         "Live app recording with voiceover and subtitles. Scan or click.")]):
    x = 0.45 + i * 4.62
    shape(s, x, 1.55, 4.48, 2.6, fill=LIGHT)
    picture(s, IMG / qr, x + 0.22, 1.8, w=1.35, border=False)
    text(s, x + 1.72, 1.75, 2.68, 2.3, [[(t, {"b": True, "s": 15, "f": "Arial"})],
                                       [(url, {"s": 11, "c": RED, "b": True})],
                                       [(extra, {"s": 12, "c": MUTED})]], space_after=8)
card(s, 0.45, 4.48, 9.1, 0.65, [[("Run it locally:  ", {"b": True}), ("./run.sh  →  http://localhost:8000", {"f": "Courier New"}),
                                  ("     API docs: /docs     Tests: ./run.sh test", {"c": MUTED})]], size=13,
     anchor=MSO_ANCHOR.MIDDLE, margin=0.2)
for sh in s.shapes:
    if sh.has_text_frame:
        for p in sh.text_frame.paragraphs:
            for r in p.runs:
                if r.text.startswith("github.com"):
                    r.hyperlink.address = "https://" + r.text
                elif r.text.startswith("demo/pramaan_demo.mp4"):
                    r.hyperlink.address = "https://github.com/yogesh4216/Pramaan/raw/master/demo/pramaan_demo.mp4"

# 14 · Hackathon requirements --------------------------------------------
s = S[13]
heading(s, "Fit with Frontier 03: Digital Infrastructure")
fits = [("DPI", "A mandate is a consent artifact for agent spending (DEPA-style); it sits alongside UPI, not instead of it"),
        ("Verifiable trust layers", "Signed mandates and hash-chained, Ed25519-signed receipts anyone can verify with the public key"),
        ("High-scale payments", "Sub-millisecond rule checks decide most cases; the LLM is called only when a case is ambiguous"),
        ("AI-resilient cybersecurity", "Catches prompt injection and look-alike payees; the LLM judge can never approve a payment")]
for i, (t, d) in enumerate(fits):
    col, row = i % 2, i // 2
    x, y = 0.45 + col * 4.62, 1.55 + row * 1.62
    shape(s, x, y, 4.48, 1.47, fill=LIGHT)
    badge(s, x + 0.16, y + 0.48, 0.5, str(i + 1))
    text(s, x + 0.8, y + 0.08, 3.6, 1.31, [[(t, {"b": True, "s": 15, "f": "Arial"})], [(d, {"s": 13, "c": MUTED})]],
         anchor=MSO_ANCHOR.MIDDLE, space_after=2)
text(s, 0.45, 4.85, 9.1, 0.5, [[("Simulated vs real:  ", {"b": True, "s": 11}),
                               ("UPI rail, VPA registry, PIN pad and agents are simulated. Pipeline, detection, signatures, "
                                "receipt chain, API and dashboard are working code.", {"s": 11, "c": MUTED})]], margin=0)

prs.save(str(OUT))
print("wrote", OUT)
