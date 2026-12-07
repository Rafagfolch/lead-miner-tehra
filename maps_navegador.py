"""Busca no Google Maps abrindo o site no navegador, como uma pessoa faria.

Não precisa de chave do Google. Usa o Microsoft Edge (que já vem no Windows)
ou o Google Chrome, controlado pelo Playwright.

Cuidados:
- Isso não é o jeito oficial do Google: pode parar de funcionar quando o Google
  mudar o visual do Maps. Se quebrar, os "seletores" lá embaixo são o que muda.
- O programa vai devagar de propósito (uma pausa entre cada lugar) e para
  se o Google pedir "não sou um robô". Nesse caso, espere um pouco e tente de novo.
"""

from __future__ import annotations

import re
import time
from urllib.parse import quote

from playwright.sync_api import Error as ErroPlaywright
from playwright.sync_api import Page, sync_playwright

PAUSA_ENTRE_LUGARES = 1.5  # segundos


def _abrir_navegador(p, mostrar: bool):
    """Tenta o Edge, depois o Chrome, depois o Chromium do Playwright."""
    for canal in ("msedge", "chrome", None):
        try:
            return p.chromium.launch(channel=canal, headless=not mostrar) if canal else \
                p.chromium.launch(headless=not mostrar)
        except ErroPlaywright:
            continue
    raise SystemExit(
        "Não encontrei Edge nem Chrome. Instale um deles ou rode: python -m playwright install chromium"
    )


def _texto(page: Page, seletor: str) -> str:
    el = page.locator(seletor).first
    try:
        if el.count():
            return (el.inner_text(timeout=2000) or "").strip()
    except ErroPlaywright:
        pass
    return ""


def _atributo(page: Page, seletor: str, attr: str) -> str:
    el = page.locator(seletor).first
    try:
        if el.count():
            return (el.get_attribute(attr, timeout=2000) or "").strip()
    except ErroPlaywright:
        pass
    return ""


def _pediu_captcha(page: Page) -> bool:
    return "/sorry/" in page.url or page.locator("form#captcha-form, iframe[src*='recaptcha']").count() > 0


def _aceitar_cookies(page: Page) -> None:
    """Na Europa o Google mostra uma tela de cookies; no Brasil quase nunca."""
    for texto in ("Rejeitar tudo", "Recusar tudo", "Reject all"):
        botao = page.get_by_role("button", name=texto)
        if botao.count():
            botao.first.click()
            page.wait_for_load_state("domcontentloaded")
            return


def _coletar_links(page: Page, limite: int) -> list[str]:
    """Rola a lista da esquerda até juntar 'limite' lugares ou chegar ao fim."""
    links: list[str] = []
    lista = page.locator('div[role="feed"]')
    if not lista.count():
        # Busca muito específica: o Maps abre direto num lugar só.
        return [page.url] if "/maps/place/" in page.url else []

    sem_novidade = 0
    while len(links) < limite and sem_novidade < 4:
        antes = len(links)
        for a in page.locator('div[role="feed"] a[href*="/maps/place/"]').all():
            href = a.get_attribute("href")
            if href and href not in links:
                links.append(href)
        if page.get_by_text(re.compile(r"chegou ao final da lista|reached the end of the list", re.I)).count():
            break
        lista.first.evaluate("el => el.scrollBy(0, el.scrollHeight)")
        time.sleep(1.5)
        sem_novidade = sem_novidade + 1 if len(links) == antes else 0
    return links[:limite]


def _ler_lugar(page: Page, url: str) -> dict | None:
    page.goto(url, wait_until="domcontentloaded")
    try:
        page.locator("h1").first.wait_for(timeout=10000)
    except ErroPlaywright:
        return None

    nome = _texto(page, "h1")
    telefone = _atributo(page, 'button[data-item-id^="phone:tel:"]', "data-item-id").replace("phone:tel:", "")
    endereco = _atributo(page, 'button[data-item-id="address"]', "aria-label")
    endereco = re.sub(r"^Endereço:\s*", "", endereco)
    site = _atributo(page, 'a[data-item-id="authority"]', "href")
    categoria = _texto(page, 'button[jsaction*="category"]')

    nota, avaliacoes = "", ""
    rotulo_nota = _atributo(page, 'div.F7nice span[role="img"], span[role="img"][aria-label*="estrela"]', "aria-label")
    m = re.search(r"(\d+[.,]\d)", rotulo_nota)
    if m:
        nota = float(m.group(1).replace(",", "."))
    rotulo_av = _atributo(page, 'span[aria-label*="avalia"]', "aria-label")
    m = re.search(r"([\d.]+)", rotulo_av)
    if m:
        avaliacoes = int(m.group(1).replace(".", ""))

    return {
        "nome": nome,
        "telefone": telefone,
        "endereco": endereco,
        "site": site,
        "categoria": categoria,
        "nota": nota,
        "avaliacoes": avaliacoes,
        "link_maps": url.split("?")[0],
    }


def buscar_maps_navegador(nicho: str, cidade: str, uf: str, limite: int, mostrar: bool = True) -> list[dict]:
    consulta = f"{nicho} em {cidade} {uf}".strip()
    url = f"https://www.google.com/maps/search/{quote(consulta)}?hl=pt-BR"
    resultados: list[dict] = []

    with sync_playwright() as p:
        navegador = _abrir_navegador(p, mostrar)
        contexto = navegador.new_context(locale="pt-BR", viewport={"width": 1280, "height": 900})
        page = contexto.new_page()
        page.goto(url, wait_until="domcontentloaded")
        _aceitar_cookies(page)
        try:
            page.locator('div[role="feed"], h1').first.wait_for(timeout=15000)
        except ErroPlaywright:
            pass
        if _pediu_captcha(page):
            navegador.close()
            raise SystemExit("O Google pediu para confirmar que não é um robô. Espere um pouco e tente de novo.")

        links = _coletar_links(page, limite)
        print(f"Achei {len(links)} lugares na lista. Lendo um por um...")

        for i, link in enumerate(links, 1):
            if _pediu_captcha(page):
                print("O Google pediu para confirmar que não é um robô. Parei aqui e salvei o que já tinha.")
                break
            dados = _ler_lugar(page, link)
            if dados and dados["nome"]:
                resultados.append(dados)
                print(f"  {i}/{len(links)} {dados['nome']}")
            time.sleep(PAUSA_ENTRE_LUGARES)

        navegador.close()
    return resultados
