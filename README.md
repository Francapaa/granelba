# Granelba

Catálogo de productos de Granelba. Sitio estático de una sola página (`index.html`), sin build ni dependencias.

## Deploy en Vercel

1. En [Vercel](https://vercel.com/new), importá este repositorio (`granelba`).
2. Framework Preset: **Other** (no hace falta configurar nada más).
3. Deploy. La raíz `/` sirve `index.html` directamente.

Cada `push` a `main` vuelve a desplegar automáticamente.

## Actualizar el catálogo

El archivo que se publica es `index.html` (raíz del repo). Si se genera una versión nueva del HTML, reemplazá `index.html` por el archivo nuevo, commiteá y pusheá:

```bash
cp <nuevo-granelba.html> index.html
git add index.html
git commit -m "Actualizar catálogo"
git push
```
