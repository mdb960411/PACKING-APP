import base64
import io
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import qrcode
import streamlit as st
from PIL import Image, ImageDraw, ImageFont, ImageOps
from reportlab.lib.pagesizes import landscape, A4
from reportlab.pdfgen import canvas

APP_TITLE = "Inser Packing Control v2"
DEFAULT_BASE_URL = "https://packing-app-zeuf3fghilqvlbnwzuwrre.streamlit.app"
DATA_DIR = Path("data")
IMG_DIR = DATA_DIR / "imagenes"
DB_PATH = DATA_DIR / "packing.db"
IMG_DIR.mkdir(parents=True, exist_ok=True)

st.set_page_config(page_title=APP_TITLE, layout="wide", page_icon="📦")

CSS = """
<style>
.block-container{padding-top:1.2rem; max-width:1380px;}
.main-card{background:#fff;border:1px solid #e5e7eb;border-radius:18px;padding:22px;box-shadow:0 8px 28px rgba(15,23,42,.06);}
.metric-card{background:linear-gradient(180deg,#ffffff,#f8fafc);border:1px solid #e5e7eb;border-radius:16px;padding:18px;}
.status-ok{color:#047857;background:#d1fae5;border-radius:999px;padding:6px 12px;font-weight:700;display:inline-block;}
.status-pend{color:#92400e;background:#fef3c7;border-radius:999px;padding:6px 12px;font-weight:700;display:inline-block;}
.status-bad{color:#991b1b;background:#fee2e2;border-radius:999px;padding:6px 12px;font-weight:700;display:inline-block;}
.small-muted{color:#64748b;font-size:13px;}
.title{font-size:30px;font-weight:800;color:#0f172a;margin-bottom:2px;}
.subtitle{font-size:14px;color:#64748b;margin-bottom:16px;}
hr{border:none;border-top:1px solid #e5e7eb;margin:18px 0;}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


def get_base_url():
    try:
        url = st.secrets.get("BASE_URL", DEFAULT_BASE_URL)
    except Exception:
        url = DEFAULT_BASE_URL
    return str(url).rstrip("/")


def init_db():
    cx = sqlite3.connect(DB_PATH)
    cx.execute("""
    CREATE TABLE IF NOT EXISTS bultos(
        id TEXT PRIMARY KEY,
        created_at TEXT,
        etiqueta_original TEXT,
        etiqueta_qr TEXT,
        cliente TEXT,
        campana TEXT,
        atencion TEXT,
        op TEXT,
        texto_items TEXT,
        items_json TEXT,
        estado TEXT,
        verified_at TEXT,
        foto_evidencia TEXT,
        observaciones TEXT,
        qr_url TEXT
    )
    """)
    cx.commit(); cx.close()


def db_exec(q, params=(), fetch=False):
    cx = sqlite3.connect(DB_PATH)
    cx.row_factory = sqlite3.Row
    cur = cx.execute(q, params)
    rows = cur.fetchall() if fetch else None
    cx.commit(); cx.close()
    return rows


def save_image(img, prefix):
    name = f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    path = IMG_DIR / name
    img.save(path)
    return str(path)


def make_qr(url, size=170):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(url); qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((size, size))


def insert_qr_on_label(label_img, qr_img):
    """Inserta QR dentro de la etiqueta original sin reconstruirla.
    Por defecto usa la zona inferior central/derecha que suele estar libre en la etiqueta Inser.
    """
    base = label_img.convert("RGB")
    w, h = base.size
    qr_size = max(70, int(h * 0.34))
    qr = qr_img.resize((qr_size, qr_size))
    # Zona inferior libre, antes del logo y arriba de la palabra BULTO FRAGIL.
    x = int(w * 0.50)
    y = int(h * 0.53)
    # Fondo blanco para asegurar lectura.
    pad = int(qr_size * 0.06)
    draw = ImageDraw.Draw(base)
    draw.rounded_rectangle((x-pad, y-pad, x+qr_size+pad, y+qr_size+pad), radius=8, fill="white", outline=(20,20,20), width=1)
    base.paste(qr, (x, y))
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", max(8, int(h*0.035)))
    except Exception:
        font = None
    draw.text((x, y + qr_size + 2), "ESCANEAR PARA VERIFICAR", fill=(0,0,0), font=font)
    return base


def create_pdf_with_label(label_img):
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=landscape(A4))
    page_w, page_h = landscape(A4)
    tmp = IMG_DIR / f"tmp_pdf_{datetime.now().timestamp()}.png"
    label_img.save(tmp)
    margin = 28
    iw, ih = label_img.size
    scale = min((page_w-2*margin)/iw, (page_h-2*margin)/ih)
    nw, nh = iw*scale, ih*scale
    c.drawImage(str(tmp), (page_w-nw)/2, (page_h-nh)/2, width=nw, height=nh)
    c.showPage(); c.save()
    try: tmp.unlink()
    except Exception: pass
    bio.seek(0)
    return bio.getvalue()


def try_ocr(img):
    try:
        import pytesseract
        gray = ImageOps.grayscale(img)
        gray = ImageOps.autocontrast(gray)
        return pytesseract.image_to_string(gray, lang="spa+eng")
    except Exception as e:
        return ""


def extract_fields(text):
    def find(pattern):
        m = re.search(pattern, text, flags=re.I)
        return m.group(1).strip() if m else ""
    cliente = find(r"Destinatario:\s*(.+)")
    campana = find(r"Campaña:\s*(.+)") or find(r"Campana:\s*(.+)")
    atencion = find(r"Atencion:\s*(.+)") or find(r"Atención:\s*(.+)")
    op = find(r"OP\s*([0-9]+)")
    bulto = find(r"(\d{4,}_\d+)")
    if not bulto:
        m = re.search(r"\b(\d{4,})[_\s-]+(\d+)\b", text)
        bulto = f"{m.group(1)}_{m.group(2)}" if m else f"PK-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    return cliente, campana, atencion, op, bulto


def crop_items_zone(img):
    w,h=img.size
    return img.crop((0, int(h*0.50), int(w*0.88), int(h*0.80)))


def row_to_dict(r):
    d=dict(r); d["items"] = json.loads(d.get("items_json") or "[]"); return d


def get_bulto(bid):
    rows = db_exec("SELECT * FROM bultos WHERE id=?", (bid,), True)
    return row_to_dict(rows[0]) if rows else None


def status_badge(estado):
    if estado == "VERIFICADO": return '<span class="status-ok">VERIFICADO</span>'
    if estado == "OBSERVADO": return '<span class="status-bad">OBSERVADO</span>'
    return '<span class="status-pend">PENDIENTE</span>'


def page_create():
    st.markdown('<div class="title">Crear bulto + QR integrado</div><div class="subtitle">Carga la etiqueta original. La app conserva su estética e inserta el QR dentro de la misma imagen.</div>', unsafe_allow_html=True)
    base_url=get_base_url()
    if not base_url.startswith("https://"):
        st.warning("BASE_URL debe ser una URL pública HTTPS.")
    up = st.file_uploader("Cargar imagen de etiqueta original", type=["png","jpg","jpeg"])
    if not up:
        st.info("Carga una etiqueta para comenzar."); return
    img=Image.open(up).convert("RGB")
    colA,colB=st.columns([1.1,1])
    with colA:
        st.image(img, caption="Etiqueta original", use_container_width=True)
        with st.expander("OCR de referencia"):
            text=try_ocr(img)
            st.text_area("Texto leído", text if text else "Sin lectura clara", height=160)
            zone=crop_items_zone(img)
            st.image(zone, caption="Zona usada como referencia para ítems", use_container_width=True)
    text=try_ocr(img)
    cliente,campana,atencion,op,bulto=extract_fields(text)
    item_text=try_ocr(crop_items_zone(img)) or ""
    with colB:
        st.markdown('<div class="main-card">', unsafe_allow_html=True)
        st.subheader("Datos del bulto")
        bulto=st.text_input("ID bulto", bulto)
        cliente=st.text_input("Cliente", cliente)
        campana=st.text_input("Campaña", campana)
        atencion=st.text_input("Atención", atencion)
        op=st.text_input("OP", op)
        st.caption("El OCR ya no convertirá toda la etiqueta en ítems. Los ítems se editan aquí.")
        default_items = [l.strip() for l in item_text.splitlines() if len(l.strip())>4]
        items_txt=st.text_area("Ítems / piezas a verificar", "\n".join(default_items[:6]), height=140)
        st.markdown('</div>', unsafe_allow_html=True)
    items=[{"nombre":x.strip(),"ok":False} for x in items_txt.splitlines() if x.strip()]
    if st.button("Guardar bulto y generar etiqueta con QR", type="primary", use_container_width=True):
        if not bulto: st.error("Debes indicar ID de bulto."); return
        qr_url=f"{base_url}/?bulto={quote(bulto)}"
        qr=make_qr(qr_url)
        label_qr=insert_qr_on_label(img, qr)
        orig_path=save_image(img,"original")
        qr_path=save_image(label_qr,"etiqueta_qr")
        db_exec("""INSERT OR REPLACE INTO bultos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bulto, datetime.now().isoformat(timespec="seconds"), orig_path, qr_path, cliente, campana, atencion, op, items_txt, json.dumps(items, ensure_ascii=False), "PENDIENTE", "", "", "", qr_url))
        st.success("Bulto creado correctamente.")
        st.image(label_qr, caption="Etiqueta final con QR integrado", use_container_width=True)
        st.download_button("Descargar etiqueta PNG", data=open(qr_path,"rb").read(), file_name=f"etiqueta_{bulto}.png", mime="image/png")
        st.download_button("Descargar PDF", data=create_pdf_with_label(label_qr), file_name=f"etiqueta_{bulto}.pdf", mime="application/pdf")
        st.code(qr_url)


def page_verify(bid):
    b=get_bulto(bid)
    if not b:
        st.error(f"No se encontró el bulto {bid}. Puede que la base local se haya reiniciado."); return
    st.markdown(f'<div class="title">Verificación de bulto {b["id"]}</div>', unsafe_allow_html=True)
    st.markdown(status_badge(b["estado"]), unsafe_allow_html=True)
    if b["estado"] != "PENDIENTE":
        st.info("Este bulto ya fue cerrado y no puede modificarse.")
    col1,col2=st.columns([1,1])
    with col1:
        if os.path.exists(b["etiqueta_qr"]): st.image(b["etiqueta_qr"], caption="Etiqueta con QR", use_container_width=True)
    with col2:
        st.write(f"**Cliente:** {b['cliente'] or '-'}")
        st.write(f"**Campaña:** {b['campana'] or '-'}")
        st.write(f"**OP:** {b['op'] or '-'}")
        st.write(f"**Creado:** {b['created_at']}")
        items=b["items"]
        checks=[]
        disabled=b["estado"]!="PENDIENTE"
        st.subheader("Checklist")
        for i,it in enumerate(items):
            checks.append(st.checkbox(it["nombre"], value=bool(it.get("ok")), key=f"it_{i}", disabled=disabled))
        foto=st.file_uploader("Foto evidencia obligatoria", type=["png","jpg","jpeg"], disabled=disabled)
        obs=st.text_area("Observaciones", value=b.get("observaciones") or "", disabled=disabled)
        if not disabled and st.button("Finalizar verificación", type="primary", use_container_width=True):
            if not all(checks): st.error("Debes marcar todos los ítems antes de finalizar."); return
            if foto is None: st.error("Debes cargar o tomar una foto antes de finalizar."); return
            foto_img=Image.open(foto).convert("RGB")
            foto_path=save_image(foto_img,"evidencia")
            for i,v in enumerate(checks): items[i]["ok"]=v
            db_exec("UPDATE bultos SET estado=?, verified_at=?, foto_evidencia=?, observaciones=?, items_json=? WHERE id=?",
                    ("VERIFICADO", datetime.now().isoformat(timespec="seconds"), foto_path, obs, json.dumps(items, ensure_ascii=False), bid))
            st.success("Bulto verificado y bloqueado."); st.rerun()


def page_dashboard():
    st.markdown('<div class="title">Dashboard supervisor</div><div class="subtitle">Consulta de bultos, evidencia, etiqueta original y etiqueta final con QR integrado.</div>', unsafe_allow_html=True)
    rows=db_exec("SELECT * FROM bultos ORDER BY created_at DESC", fetch=True)
    data=[row_to_dict(r) for r in rows]
    if not data: st.info("Aún no hay bultos creados."); return
    df=pd.DataFrame([{k:d.get(k) for k in ["id","cliente","campana","op","estado","created_at","verified_at"]} for d in data])
    c1,c2,c3=st.columns(3)
    c1.metric("Total", len(df)); c2.metric("Pendientes", int((df.estado=="PENDIENTE").sum())); c3.metric("Verificados", int((df.estado=="VERIFICADO").sum()))
    q=st.text_input("Buscar por bulto, cliente, campaña u OP")
    show=df.copy()
    if q:
        mask=show.apply(lambda r: q.lower() in " ".join(map(str,r.values)).lower(), axis=1)
        show=show[mask]
    st.dataframe(show, use_container_width=True, hide_index=True)
    selected=st.selectbox("Ver detalle", show["id"].tolist() if len(show) else [])
    if not selected: return
    b=get_bulto(selected)
    st.markdown('<div class="main-card">', unsafe_allow_html=True)
    st.markdown(f"### Detalle etiqueta {b['id']}", unsafe_allow_html=True)
    st.markdown(status_badge(b["estado"]), unsafe_allow_html=True)
    a,bcol=st.columns([1.2,1])
    with a:
        tabs=st.tabs(["Etiqueta original", "Etiqueta con QR", "Evidencia"])
        with tabs[0]:
            if os.path.exists(b["etiqueta_original"]): st.image(b["etiqueta_original"], use_container_width=True)
        with tabs[1]:
            if os.path.exists(b["etiqueta_qr"]): st.image(b["etiqueta_qr"], use_container_width=True)
        with tabs[2]:
            if b.get("foto_evidencia") and os.path.exists(b["foto_evidencia"]): st.image(b["foto_evidencia"], use_container_width=True)
            else: st.info("Sin evidencia cargada.")
    with bcol:
        st.write(f"**Cliente:** {b['cliente'] or '-'}")
        st.write(f"**Campaña:** {b['campana'] or '-'}")
        st.write(f"**Atención:** {b['atencion'] or '-'}")
        st.write(f"**OP:** {b['op'] or '-'}")
        st.write(f"**Creado:** {b['created_at']}")
        st.write(f"**Verificado:** {b['verified_at'] or '-'}")
        st.write("**URL QR:**"); st.code(b["qr_url"])
        st.write("**Ítems verificados:**")
        for it in b["items"]:
            st.write(("✅ " if it.get("ok") else "⬜ ") + it["nombre"])
        if b.get("observaciones"): st.info(b["observaciones"])
    st.markdown('</div>', unsafe_allow_html=True)


def main():
    init_db()
    params=st.query_params
    if "bulto" in params:
        bid=params.get("bulto")
        page_verify(bid); return
    st.sidebar.title("Inser Packing")
    st.sidebar.caption("Control de bultos v2")
    page=st.sidebar.radio("Menú", ["Crear bulto", "Dashboard supervisor"])
    st.sidebar.markdown("---")
    st.sidebar.write("BASE_URL actual:")
    st.sidebar.code(get_base_url())
    if page=="Crear bulto": page_create()
    else: page_dashboard()

if __name__ == "__main__":
    main()
