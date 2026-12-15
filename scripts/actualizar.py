#!/usr/bin/env python3
"""Sincroniza catalogo.json con el catálogo público del proveedor (lbs1.odoo.com).

- Recorre el listado (/shop y sus categorías) para obtener productos, nombres, imágenes y categorías.
- Consulta /website_sale/get_combination_info por producto para precio y stock reales.
- Aplica el recargo comercial (10%) y escribe catalogo.json solo si hubo cambios.

Solo usa la librería estándar de Python.
"""
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from html import unescape
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

BASE = 'https://lbs1.odoo.com'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 GranelbaCatalogo/1.0')
OUTPUT = Path('catalogo.json')
MARKUP = Decimal('1.10')
WORKERS = 8
PPG = 200                 # productos por página que se le piden al listado
RPC_WORKERS = 4
RPC_ATTEMPTS = 4
MIN_RATIO = 0.85          # si el catálogo cae más de 15%, se aborta
MAX_ERROR_RATIO = 0.05    # tolerancia de fallos de red/parseo en el listado
MAX_ZERO_PRICE_RATIO = 0.20

LISTING_RE = re.compile(r'<div class="oe_product ')
NAME_RE = re.compile(r'itemprop="name"[^>]*content="([^"]*)"')
ID_RE = re.compile(r'/shop/[^"]*-(\d+)')
PRICE_RE = re.compile(r'itemprop="price"[^>]*>([\d.]+)<')
IMAGE_RE = re.compile(r'<img[^>]+src="([^"]*web/image[^"]*)"')
PAGE_RE = re.compile(r'href="(/shop[^"]*?/page/\d+[^"?]*)(?:\?[^"]*)?"')
CAT_RE = re.compile(r'<a[^>]+href="(/shop/category/[^"?#]+)(?:\?[^"]*)?"[^>]*>(.*?)</a>', re.S)
TAG_RE = re.compile(r'<[^>]+>')


def fetch_text(path, tries=3, timeout=25):
    last = None
    for attempt in range(tries):
        try:
            url = urljoin(BASE, path) + ('&' if '?' in path else '?') + f'ppg={PPG}'
            req = Request(url, headers={'User-Agent': UA})
            with urlopen(req, timeout=timeout) as response:
                return response.read().decode('utf-8', 'ignore')
        except Exception as err:  # noqa: BLE001 - reintento genérico de red
            last = err
            if attempt + 1 < tries:
                time.sleep(1 + attempt)
    raise last


def fetch_combination(template_id):
    payload = json.dumps({
        'jsonrpc': '2.0',
        'method': 'call',
        'params': {
            'product_template_id': template_id,
            'product_id': False,
            'add_qty': 1,
            'pricelist_id': False,
            'combination': [],
        },
        'id': 1,
    }).encode()
    last = None
    for attempt in range(RPC_ATTEMPTS):
        try:
            time.sleep(random.uniform(0.05, 0.2))
            req = Request(
                urljoin(BASE, '/website_sale/get_combination_info'),
                data=payload,
                headers={
                    'Content-Type': 'application/json',
                    'Accept': 'application/json, text/javascript, */*; q=0.01',
                    'X-Requested-With': 'XMLHttpRequest',
                    'User-Agent': UA,
                },
            )
            with urlopen(req, timeout=30) as response:
                body = json.loads(response.read())
            if 'error' in body:
                raise RuntimeError(body['error'].get('message', 'error de Odoo'))
            return body.get('result') or {}
        except HTTPError as err:
            last = err
            pause = 20 if err.code in (403, 429, 503) else 2
        except Exception as err:  # noqa: BLE001 - se reintenta
            last = err
            pause = 2
        if attempt + 1 < RPC_ATTEMPTS:
            time.sleep(pause * (attempt + 1) + random.random() * 2)
    raise last


def query_stock(ids, workers, label='stock'):
    results, failures, samples = {}, [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {pool.submit(fetch_combination, pid): pid for pid in ids}
        for future in as_completed(jobs):
            pid = jobs[future]
            try:
                results[pid] = future.result()
            except Exception as err:  # noqa: BLE001 - se usa el dato previo
                failures.append(pid)
                if len(samples) < 3:
                    samples.append(f'{pid}: {err}')
            done = len(results) + len(failures)
            if done % 250 == 0:
                print(f'{label} consultado={done} fallos={len(failures)}', flush=True)
    return results, failures, samples


def parse_page(doc):
    cards = []
    starts = [m.start() for m in LISTING_RE.finditer(doc)]
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else doc.find('</form>', start)
        chunk = doc[start:end if end > start else len(doc)]
        name = NAME_RE.search(chunk)
        ident = ID_RE.search(chunk)
        if not name or not ident:
            continue
        image = IMAGE_RE.search(chunk)
        price = PRICE_RE.search(chunk)
        cards.append({
            'id': int(ident.group(1)),
            'name': re.sub(r'\s+', ' ', unescape(name.group(1))).strip(),
            'price': Decimal(price.group(1)) if price else None,
            'image': urljoin(BASE, image.group(1)) if image else '',
        })
    categories = {}
    for match in CAT_RE.finditer(doc):
        label = re.sub(r'\s+', ' ', unescape(TAG_RE.sub(' ', match.group(2)))).strip()
        if label:
            categories[match.group(1)] = label
    pages = {urlsplit(m.group(1)).path for m in PAGE_RE.finditer(doc)}
    return cards, categories, pages


def root_of(path):
    if path.startswith('/shop/category/'):
        return '/'.join(path.split('/')[:4])
    return '/shop'


def crawl(starts, discover_categories=False):
    queue = list(dict.fromkeys(starts))
    seen = set(queue)
    visited = {}
    errors = {}
    categories = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while queue:
            batch, queue = queue[:WORKERS], queue[WORKERS:]
            jobs = {pool.submit(fetch_text, path): path for path in batch}
            for future in as_completed(jobs):
                path = jobs[future]
                try:
                    cards, cats, links = parse_page(future.result())
                except Exception as err:  # noqa: BLE001 - se registra y se sigue
                    errors[path] = str(err)
                    continue
                visited[path] = cards
                if path == '/shop':
                    categories.update(cats)
                    if discover_categories:
                        for link in cats:
                            if link not in seen:
                                seen.add(link)
                                queue.append(link)
                for link in links:
                    if link not in seen:
                        seen.add(link)
                        queue.append(link)
            print(f'paginas={len(visited)} pendientes={len(queue)} errores={len(errors)}', flush=True)
    return visited, categories, errors


def consolidate(visited, categories):
    products = {}
    for path, cards in visited.items():
        root = root_of(path)
        for card in cards:
            item = products.setdefault(card['id'], {
                'name': card['name'],
                'image': card['image'],
                'price': card['price'],
                'categories': set(),
                'paths': set(),
            })
            if card['image'] and not item['image']:
                item['image'] = card['image']
            if root != '/shop' and root in categories:
                item['categories'].add(categories[root])
            item['paths'].add(path)
    return products


def money(value):
    return (value * MARKUP).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def load_previous():
    if not OUTPUT.exists():
        return {}
    try:
        data = json.loads(OUTPUT.read_text())
    except Exception:  # noqa: BLE001 - archivo corrupto: se reconstruye
        return {}
    items = data.get('productos') if isinstance(data, dict) else data
    return {int(p['id']): p for p in items or [] if 'id' in p}


def main():
    previous = load_previous()
    visited, categories, errors = crawl(['/shop'])
    products = consolidate(visited, categories)

    total_pages = len(visited) + len(errors)
    print(f'paginas={total_pages} ok={len(visited)} errores={len(errors)} productos={len(products)}', flush=True)
    if total_pages and len(errors) / total_pages > MAX_ERROR_RATIO:
        print(f'ABORTO: {len(errors)} de {total_pages} páginas fallaron', file=sys.stderr)
        return 2
    if not products:
        print('ABORTO: no se encontró ningún producto', file=sys.stderr)
        return 2

    new_ids = [pid for pid in products if pid not in previous]
    full = (os.environ.get('CATEGORIAS_COMPLETAS') == '1'
            or not previous
            or datetime.now().day == 1
            or bool(new_ids))
    if full and categories:
        print(f'categorias: recorrido completo de {len(categories)} (nuevos={len(new_ids)})', flush=True)
        more, _, more_errors = crawl(list(categories))
        visited.update(more)
        errors.update(more_errors)
        products = consolidate(visited, categories)
        total_pages = len(visited) + len(errors)
        if total_pages and len(errors) / total_pages > MAX_ERROR_RATIO:
            print(f'ABORTO: {len(errors)} de {total_pages} páginas fallaron', file=sys.stderr)
            return 2
        print(f'paginas={total_pages} errores={len(errors)} productos={len(products)}', flush=True)
    else:
        print('categorias: sin cambios, se conservan las del catálogo anterior', flush=True)

    ids = sorted(products)
    results, failures, samples = query_stock(ids, RPC_WORKERS)
    if failures:
        print(f'reintento de stock para {len(failures)} productos en 60s', flush=True)
        time.sleep(60)
        retry_results, failures, more = query_stock(
            failures, max(2, RPC_WORKERS // 2), 'stock reintento')
        results.update(retry_results)
        samples += more
    if failures:
        print(f'AVISO: sin dato de stock para {len(failures)} de {len(ids)}; '
              f'se conserva el último conocido. Ejemplos: {samples[:2]}', flush=True)

    items, zero_prices, warnings = [], 0, 0
    for pid in ids:
        product = products[pid]
        old = previous.get(pid)
        info = results.get(pid)

        wholesale = None
        if info is not None:
            value = info.get('price')
            wholesale = Decimal(str(value)) if value is not None else None
        if wholesale is None:
            wholesale = product['price']
        if wholesale is None and old is not None:
            warnings += 1
            items.append({'id': pid, 'n': product['name'], 'c': sorted(product['categories']) or old.get('c', []),
                          'p': old.get('p', 0), 'i': product['image'] or old.get('i', ''),
                          's': old.get('s', 1)})
            continue
        if wholesale is None:
            wholesale = Decimal('0')
        price = money(wholesale) if wholesale > 0 else Decimal('0')
        if price == 0:
            zero_prices += 1

        if info is None:
            warnings += 1
            stock = old.get('s', 1) if old else 1
        else:
            storable = bool(info.get('is_storable', True))
            blocked = bool(info.get('prevent_zero_price_sale', False))
            free_qty = float(info.get('free_qty') or 0)
            stock = 0 if (storable and not blocked and free_qty <= 0) else 1

        items.append({
            'id': pid,
            'n': product['name'],
            'c': sorted(product['categories']) or (old or {}).get('c', []),
            'p': float(price),
            'i': product['image'] or (old or {}).get('i', ''),
            's': stock,
        })

    if zero_prices / len(items) > MAX_ZERO_PRICE_RATIO:
        print(f'ABORTO: {zero_prices} productos con precio cero', file=sys.stderr)
        return 2
    if previous and len(items) < len(previous) * MIN_RATIO:
        print(f'ABORTO: {len(items)} productos contra {len(previous)} previos', file=sys.stderr)
        return 2

    old_json = [{'id': p['id'], 'n': p['n'], 'c': p.get('c', []), 'p': p.get('p'),
                 'i': p.get('i', ''), 's': p.get('s', 1)} for p in previous.values()]
    same = len(old_json) == len(items) and not any(
        old_json[i] != items[i] for i in range(len(items))
    ) if previous else False

    if same:
        print('Sin cambios en el catálogo; no se escribe el archivo.')
        return 0

    previous_prices = {p['id']: p.get('p') for p in previous.values()}
    changed = sum(1 for p in items if p['id'] in previous_prices and previous_prices[p['id']] != p['p'])
    added = len([p for p in items if p['id'] not in previous])
    removed = len([p for p in previous if p not in {i['id'] for i in items}])
    out_of_stock = sum(1 for p in items if p['s'] == 0)

    OUTPUT.write_text(json.dumps({
        'actualizado': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'productos': items,
    }, ensure_ascii=False, separators=(',', ':')) + '\n')
    Path('.resumen-catalogo').write_text(
        f'{len(items)} productos, {out_of_stock} sin stock, {changed} precios actualizados, '
        f'{added} nuevos, {removed} dados de baja, {warnings} avisos\n'
    )
    print(f'OK productos={len(items)} sin_stock={out_of_stock} precios={changed} '
          f'nuevos={added} bajas={removed} avisos={warnings}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
