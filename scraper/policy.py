from __future__ import annotations

# Portfolio-aware topic scoring. Intentionally contains policy themes only, never client names.
HIGH = {
    'DSA / digitální služby','Digitální regulace','Hazard','Obaly',
    'Mobilita a doprava','Platby a digitální finance','E-commerce','Alkohol',
    'DPH / nepřímé daně','Spotřební daně'
}
MEDIUM = {
    'Reklama','Odpady','Spotřebitel','Potraviny','Tabák / nikotin','Daně',
    'Hospodářství','Energetika','Pracovní právo / platformy','Udržitelnost',
    'Voda','Soutěž','Výrobky / bezpečnost','Finanční trh'
}

def cat_for(text, rules):
    t=(text or '').lower(); out=[]
    for r in rules:
        if r.get('enabled', True) and any(str(k).lower() in t for k in r.get('keywords', [])):
            out.append(r['name'])
    return out or ['Ostatní']

def relevance(cats):
    c=set(cats or [])
    if 'Mezinárodní zdanění' in c and not (c & HIGH):return 'nízká'
    if c & HIGH:return 'vysoká'
    if c & MEDIUM:return 'střední'
    return 'nízká'
