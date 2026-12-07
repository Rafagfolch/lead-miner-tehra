"""Lead miner da Tehra: encontra negócios de um nicho numa cidade e gera uma planilha.

Uso (na pasta do projeto):

    python lead_miner.py --nicho "salão de beleza" --cidade "Itajubá" --uf MG
    python lead_miner.py --nicho barbearia --cidade "Pouso Alegre" --uf MG --limite 40

O resultado vai para a pasta leads/, num arquivo .csv que abre no LibreOffice ou no Excel.

De onde vêm os dados (--fonte):
- maps: abre o Google Maps no navegador e copia os dados da tela. Grátis, sem chave.
  É o padrão quando não há chave do Google. Não é o jeito oficial: pode quebrar
  quando o Google mudar o site. Veja maps_navegador.py.
- google: Places API (New), o jeito oficial. Precisa de GOOGLE_MAPS_API_KEY no .env.
  É o padrão quando a chave existe.
- osm: OpenStreetMap, grátis e sem chave, mas com bem menos lugares.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

import json

import httpx
from dotenv import load_dotenv

PASTA_SAIDA = Path(__file__).resolve().parent / "leads"

COLUNAS = [
    "nome",
    "categoria",
    "telefone",
    "whatsapp_provavel",
    "link_whatsapp",
    "endereco",
    "site",
    "instagram",
    "nota",
    "avaliacoes",
    "link_maps",
    "fonte",
]


# ---------------------------------------------------------------- telefones


def so_digitos(texto: str | None) -> str:
    return re.sub(r"\D", "", texto or "")


def normalizar_telefone(texto: str | None) -> str:
    """Devolve o número no formato 55 + DDD + número, ou '' se não der para entender."""
    d = so_digitos(texto)
    if d.startswith("0"):
        d = d.lstrip("0")
    if len(d) in (10, 11):
        d = "55" + d
    if len(d) in (12, 13) and d.startswith("55"):
        return d
    return ""


def eh_celular(numero_55: str) -> bool:
    """Celular no Brasil: 55 + DDD (2) + 9 dígitos começando com 9."""
    return len(numero_55) == 13 and numero_55[4] == "9"


def telefone_bonito(numero_55: str, original: str | None) -> str:
    if not numero_55:
        return (original or "").strip()
    ddd, resto = numero_55[2:4], numero_55[4:]
    meio = len(resto) - 4
    return f"({ddd}) {resto[:meio]}-{resto[meio:]}"


def montar_lead(
    *,
    nome: str,
    telefone: str | None,
    categoria: str = "",
    endereco: str = "",
    site: str = "",
    instagram: str = "",
    nota: float | str = "",
    avaliacoes: int | str = "",
    link_maps: str = "",
    fonte: str,
) -> dict:
    numero = normalizar_telefone(telefone)
    celular = eh_celular(numero)
    if not instagram and "instagram.com" in (site or ""):
        instagram, site = site, ""
    return {
        "nome": nome.strip(),
        "categoria": categoria,
        "telefone": telefone_bonito(numero, telefone),
        "whatsapp_provavel": "sim" if celular else ("não" if numero else ""),
        "link_whatsapp": f"https://wa.me/{numero}" if celular else "",
        "endereco": endereco,
        "site": site,
        "instagram": instagram,
        "nota": nota,
        "avaliacoes": avaliacoes,
        "link_maps": link_maps,
        "fonte": fonte,
    }


# ---------------------------------------------------------------- Google Maps

URL_GOOGLE = "https://places.googleapis.com/v1/places:searchText"
CAMPOS_GOOGLE = ",".join(
    [
        "places.displayName",
        "places.formattedAddress",
        "places.nationalPhoneNumber",
        "places.internationalPhoneNumber",
        "places.websiteUri",
        "places.rating",
        "places.userRatingCount",
        "places.googleMapsUri",
        "places.businessStatus",
        "nextPageToken",
    ]
)


def buscar_google(nicho: str, cidade: str, uf: str, limite: int, chave: str) -> list[dict]:
    """O Google devolve até 20 por página e no máximo 60 por busca."""
    consulta = f"{nicho} em {cidade} - {uf}" if uf else f"{nicho} em {cidade}"
    leads: list[dict] = []
    token = None
    with httpx.Client(timeout=30) as cliente:
        while len(leads) < limite:
            corpo = {
                "textQuery": consulta,
                "languageCode": "pt-BR",
                "regionCode": "BR",
                "pageSize": min(20, limite - len(leads)),
            }
            if token:
                corpo["pageToken"] = token
            r = cliente.post(
                URL_GOOGLE,
                json=corpo,
                headers={"X-Goog-Api-Key": chave, "X-Goog-FieldMask": CAMPOS_GOOGLE},
            )
            if r.status_code != 200:
                raise SystemExit(f"O Google recusou a busca ({r.status_code}): {r.text[:300]}")
            dados = r.json()
            for p in dados.get("places", []):
                if p.get("businessStatus") == "CLOSED_PERMANENTLY":
                    continue
                leads.append(
                    montar_lead(
                        nome=p.get("displayName", {}).get("text", ""),
                        telefone=p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber"),
                        endereco=p.get("formattedAddress", ""),
                        site=p.get("websiteUri", ""),
                        nota=p.get("rating", ""),
                        avaliacoes=p.get("userRatingCount", ""),
                        link_maps=p.get("googleMapsUri", ""),
                        fonte="Google Maps",
                    )
                )
            token = dados.get("nextPageToken")
            if not token:
                break
    return leads


# ---------------------------------------------------------------- OpenStreetMap

# Servidores públicos do OpenStreetMap: se um estiver fora do ar, tenta o próximo.
URLS_OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

# Palavra do nicho (sem acento) -> etiquetas do OpenStreetMap.
ETIQUETAS_OSM = {
    "salao": ['["shop"="hairdresser"]', '["shop"="beauty"]'],
    "cabele": ['["shop"="hairdresser"]'],
    "barb": ['["shop"="hairdresser"]["hairdresser"="barber"]', '["shop"="barber"]'],
    "estetica": ['["shop"="beauty"]', '["beauty"]'],
    "manicure": ['["shop"="beauty"]["beauty"~"nails"]', '["shop"="nails"]'],
    "unha": ['["shop"="beauty"]["beauty"~"nails"]', '["shop"="nails"]'],
    "clinica": ['["amenity"="clinic"]', '["healthcare"="clinic"]'],
    "dentist": ['["amenity"="dentist"]'],
    "odonto": ['["amenity"="dentist"]'],
    "fisio": ['["healthcare"="physiotherapist"]'],
    "massag": ['["shop"="massage"]'],
    "tatu": ['["shop"="tattoo"]'],
    "pet": ['["shop"="pet_grooming"]', '["shop"="pet"]'],
    "veterin": ['["amenity"="veterinary"]'],
    "academia": ['["leisure"="fitness_centre"]'],
    "pilates": ['["sport"="pilates"]'],
}


def sem_acento(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn"
    )


def buscar_osm(nicho: str, cidade: str, uf: str, limite: int) -> list[dict]:
    chave_nicho = sem_acento(nicho)
    filtros = [f for palavra, fs in ETIQUETAS_OSM.items() if palavra in chave_nicho for f in fs]
    # Sempre procura também pelo nome (ex.: "Barbearia do Zé").
    palavra_nome = re.escape(nicho.split()[0])
    filtros.append(f'["name"~"{palavra_nome}",i]')

    area = f'area["name"="{cidade}"]["boundary"="administrative"]["admin_level"="8"]'
    if uf:
        area = (
            f'area["ISO3166-2"="BR-{uf.upper()}"]->.estado;'
            f'area["name"="{cidade}"]["admin_level"="8"](area.estado)'
        )
    partes = "".join(f"nwr{f}(area.cidade);" for f in filtros)
    consulta = f"[out:json][timeout:60];{area}->.cidade;({partes});out center tags;"

    dados = None
    for url in URLS_OVERPASS:
        try:
            r = httpx.post(
                url,
                data={"data": consulta},
                headers={"User-Agent": "tehra-lead-miner/1.0"},
                timeout=90,
            )
            if r.status_code == 200 and "elements" in r.text[:200]:
                dados = r.json()
                break
        except httpx.HTTPError:
            continue
    if dados is None:
        raise SystemExit("O OpenStreetMap não respondeu agora. Tente de novo daqui a pouco.")

    leads, vistos = [], set()
    for e in dados.get("elements", []):
        t = e.get("tags", {})
        nome = t.get("name")
        if not nome or nome in vistos:
            continue
        vistos.add(nome)
        endereco = ", ".join(
            x
            for x in [
                " ".join(filter(None, [t.get("addr:street"), t.get("addr:housenumber")])),
                t.get("addr:suburb", ""),
                cidade,
            ]
            if x
        )
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        leads.append(
            montar_lead(
                nome=nome,
                telefone=t.get("phone") or t.get("contact:phone") or t.get("contact:whatsapp")
                or t.get("mobile") or t.get("contact:mobile"),
                endereco=endereco,
                site=t.get("website") or t.get("contact:website", ""),
                instagram=t.get("contact:instagram", ""),
                link_maps=f"https://www.google.com/maps/search/?api=1&query={lat},{lon}" if lat else "",
                fonte="OpenStreetMap",
            )
        )
        if len(leads) >= limite:
            break
    return leads


# ---------------------------------------------------------------- planilha


def nome_arquivo(nicho: str, cidade: str) -> Path:
    def slug(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", sem_acento(s)).strip("-")

    return PASTA_SAIDA / f"{slug(nicho)}-{slug(cidade)}-{date.today().isoformat()}.csv"


def salvar_json(leads: list[dict], caminho: Path) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(leads, ensure_ascii=False, indent=2), encoding="utf-8")


def salvar_csv(leads: list[dict], caminho: Path) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    # Ponto e vírgula + BOM: o Excel em português abre direto, com acentos certos.
    with caminho.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUNAS, delimiter=";")
        w.writeheader()
        w.writerows(leads)


def ordenar(leads: list[dict]) -> list[dict]:
    """Primeiro quem tem WhatsApp, depois quem tem mais avaliações."""

    def peso(lead: dict):
        avaliacoes = lead["avaliacoes"] if isinstance(lead["avaliacoes"], int) else 0
        return (lead["whatsapp_provavel"] != "sim", not lead["telefone"], -avaliacoes)

    return sorted(leads, key=peso)


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    p = argparse.ArgumentParser(description="Encontra negócios de um nicho numa cidade.")
    p.add_argument("--nicho", required=True, help='ex.: "salão de beleza", barbearia, "clínica de estética"')
    p.add_argument("--cidade", required=True, help='ex.: "Itajubá"')
    p.add_argument("--uf", default="", help="sigla do estado, ex.: MG")
    p.add_argument("--limite", type=int, default=60, help="máximo de resultados (Google: até 60)")
    p.add_argument("--fonte", choices=["auto", "maps", "google", "osm"], default="auto")
    p.add_argument("--escondido", action="store_true", help="não mostra a janela do navegador (fonte maps)")
    p.add_argument("--json", action="store_true", help="salva também um arquivo .json")
    a = p.parse_args(argv)

    chave = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    fonte = a.fonte
    if fonte == "auto":
        fonte = "google" if chave else "maps"
    if fonte == "google" and not chave:
        raise SystemExit("Falta a GOOGLE_MAPS_API_KEY no .env para buscar no Google Maps.")

    nomes = {"google": "Google Maps (API)", "maps": "Google Maps (navegador)", "osm": "OpenStreetMap"}
    print(f"Buscando {a.nicho} em {a.cidade} {a.uf} ({nomes[fonte]})...")
    if fonte == "maps":
        from maps_navegador import buscar_maps_navegador

        brutos = buscar_maps_navegador(a.nicho, a.cidade, a.uf, a.limite, mostrar=not a.escondido)
        leads = [montar_lead(**b, fonte="Google Maps (navegador)") for b in brutos]
    elif fonte == "google":
        leads = buscar_google(a.nicho, a.cidade, a.uf, a.limite, chave)
    else:
        leads = buscar_osm(a.nicho, a.cidade, a.uf, a.limite)

    leads = ordenar(leads)
    caminho = nome_arquivo(a.nicho, a.cidade)
    salvar_csv(leads, caminho)
    if a.json:
        salvar_json(leads, caminho.with_suffix(".json"))

    com_whats = sum(1 for x in leads if x["whatsapp_provavel"] == "sim")
    print(f"{len(leads)} encontrados, {com_whats} com provável WhatsApp.")
    print(f"Planilha salva em: {caminho}")


if __name__ == "__main__":
    main(sys.argv[1:])
