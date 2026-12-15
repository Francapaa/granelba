# Granelba

Catálogo de productos de Granelba. Sitio estático (`index.html` + `catalogo.json`), sin build ni base de datos.

- `index.html`: la página. Lee `catalogo.json` al cargar y renderiza el catálogo con carrito.
- `catalogo.json`: los productos (nombre, categorías, precio de venta, imagen y stock). Es la fuente de verdad del sitio.

## Actualización automática

Un cron de GitHub Actions sincroniza el catálogo cada 3 días con el sitio público del proveedor:

1. Recorre el listado `/shop` (7 páginas de 200 productos) para obtener productos, nombres, imágenes y precios.
2. Consulta `/website_sale/get_combination_info` por producto para precio y stock reales.
3. Aplica el 10% de recargo comercial y reescribe `catalogo.json` solo si hubo cambios.
4. Commitea y hace push, y Vercel redeploya automáticamente.

Las categorías (80) son estables, así que solo se relevan una vez al mes, cuando aparece un producto nuevo o si se corre el workflow a mano con la variable `CATEGORIAS_COMPLETAS=1`. En el resto de las corridas se conservan las del catálogo anterior.

Workflow: `.github/workflows/actualizar-catalogo.yml` (también se puede disparar a mano desde la pestaña **Actions**).

Reglas de seguridad: si el relevamiento falla más del 5% de las páginas, si el catálogo cae más del 15% o si hay más del 20% de precios en cero, el script aborta **sin** escribir nada y el sitio queda como estaba.

Los productos sin stock se muestran con el sello "Sin stock" y no se pueden agregar al carrito.

## Correr la actualización a mano

```bash
python3 scripts/actualizar.py
```

No necesita dependencias: usa solo la librería estándar. Tarda un par de minutos (≈7 páginas + una consulta por producto; ≈87 páginas cuando toca relevar categorías).

## Deploy en Vercel

Proyecto `granelba` conectado a este repositorio, Framework Preset **Other**. La raíz `/` sirve `index.html` y `catalogo.json`. Cada push a `main` redeploya.

Dominio: `granelba.com.ar` y `www.granelba.com.ar` (DNS en Vercel, delegado desde NIC.ar).
