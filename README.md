# Pliego

Suite PDF original que trabaja en tu equipo, sin subir los documentos a ninguna web.

- **En el navegador, sin instalar:** https://javiermendoza12345.github.io/pliego/
- **Para Windows**, con todas las herramientas: sigue leyendo. El servidor solo escucha en `127.0.0.1`.

## Qué hace
40 herramientas: unir, dividir, organizar, renombrar por contenido, editar marcadores, comprimir (también hasta un tamaño exacto), OCR, convertir desde y hacia Office, imágenes, web y PDF/A, editar, formularios, rellenar en lote desde Excel, marcas de agua, traducir, resumir, preguntar al documento, firmar, verificar firmas, cifrar, censurar, quitar datos ocultos y comparar.

- **Continuar con:** el resultado de una herramienta pasa a la siguiente sin descargarlo.
- **Ver:** muestra el resultado antes de descargarlo y lo compara con el original.
- **Editor:** deshacer (Ctrl+Z), rehacer (Ctrl+Y), borrar (Supr) y mover con las flechas. Avisa si sales con cambios sin guardar.
- **Cancelar:** cualquier trabajo en marcha o en cola.
- **Flujos automáticos:** guarda una cadena de herramientas y repítela.
- **Carpetas vigiladas:** a cada archivo nuevo se le aplica un flujo. El resultado va a `Pliego - Listos` y el original no se toca.
- **Ajustes:** arrancar con Windows, menú del botón derecho en el Explorador y firmas guardadas. Todo empieza desactivado.

## Versión para el navegador
Es el mismo motor de Python, ejecutado dentro de la página con [Pyodide](https://pyodide.org). Tiene 36 de las 40 herramientas: faltan «Web a PDF», «Traducir», «Preguntar al documento» y «Comprobar PDF/A». Tampoco hay sello de tiempo, carpetas vigiladas ni ajustes, y Office a PDF solo admite `.docx`, `.xlsx` y `.pptx` con diseño simplificado.

Los documentos no se suben. La página descarga sus librerías de `cdn.jsdelivr.net` y `files.pythonhosted.org`, y su política de seguridad le impide conectarse a cualquier otro sitio. La primera vez tarda más; después el navegador reutiliza lo descargado. Al cerrar la pestaña se borra todo menos los flujos guardados, que no incluyen contraseñas ni archivos.

`docs/` se genera; no lo edites a mano (salvo `docs/windows/`, la presentación). Después de cambiar `engine/`, `static/` o `web/`:
```powershell
.venv\Scripts\python.exe web\build.py
.venv\Scripts\python.exe -m http.server 8080 --bind 127.0.0.1 --directory docs
```

## Instalación (Windows, Python 3.13)
Doble clic en `Instalar Pliego.cmd`. Instala los componentes y crea los accesos directos del escritorio y del menú Inicio. Para crear solo los accesos: `powershell -ExecutionPolicy Bypass -File instalar.ps1 -SoloIconos`.

## Uso
Abre **Pliego** desde el escritorio. Se abre en su propia ventana y sigue funcionando al cerrarla, para atender las carpetas vigiladas; para salir del todo, usa «Cerrar Pliego» en el menú. `Iniciar Pliego.cmd` hace lo mismo con una consola visible. Otro puerto: `.venv\Scripts\python.exe app.py 9000`.

## Pruebas
```powershell
.venv\Scripts\python.exe tests\test_engine.py
.venv\Scripts\python.exe tests\test_app.py
.venv\Scripts\python.exe tests\test_ui.py
.venv\Scripts\python.exe tests\test_web.py
```
`test_engine.py --online` añade traducción, web, sello de tiempo, veraPDF e IA local. También acepta nombres de pruebas sueltas, como `t_ocr`. `test_ui.py` maneja la interfaz con Chrome o Edge oculto, y `test_web.py` hace lo mismo con la versión web (necesita internet). En GitHub se instala y se prueba todo en un Windows limpio con cada cambio (`.github/workflows/pruebas.yml`).

## Código
- `engine/`: operaciones por temas; la interfaz se genera a partir de `engine/catalogue.py`.
- `workers.py`: procesos de trabajo que se pueden cancelar.
- `watch.py`: carpetas vigiladas. `local_ai.py`: modelo de IA. `verapdf.py`: validación PDF/A.
- `windows.py`: arranque, menú y cifrado de Windows. `send.py`: recibe los archivos del menú.
- `app.py`: servidor y API. `static/`: interfaz sin dependencias.
- `web/`: lo propio de la versión web. `browser.py` adapta el motor, `worker.js` lo ejecuta, `backend.js` sustituye al servidor y `build.py` genera `docs/`.
- `data/` (no se sube): modelos, flujos, carpetas vigiladas, firmas guardadas (cifradas) y `pliego.log`.

## Notas
- **Internet:** solo se usa en «Web a PDF» y para descargar, la primera vez, los modelos de idioma (100 MB por par), la IA local (1,5 GB) y veraPDF (12 MB). El sello de tiempo, si lo eliges, envía a DigiCert o FreeTSA una huella de la firma. Los documentos nunca salen del equipo.
- **IA local:** Qwen2.5-1.5B-Instruct (Apache 2.0). Necesita unos 2 GB de memoria libre. Es un modelo pequeño: comete errores, así que revisa lo que escribe.
- **Censurar:** la detección automática busca formatos conocidos; revisa siempre el resultado.
- **Office a PDF:** sin LibreOffice se conserva el contenido, pero el diseño complejo se simplifica (en Excel y PowerPoint no salen gráficos). Si LibreOffice está instalado, se usa solo, y «Ajustar al ancho de la página» evita que las hojas anchas de Excel se partan.
- **Certificado propio:** detecta cambios en el documento, pero no acredita identidad ante terceros.
- **Verificar firmas:** la identidad se contrasta con los certificados que reconoce Windows y no se consulta si fueron revocados.
- **Renombrar:** reconoce fechas, folios, RFC y totales habituales. Los originales no cambian; revisa la lista de nombres.
- **PDF/A:** se generan los metadatos y el perfil de color de PDF/A-2b; «Comprobar PDF/A» lo valida con veraPDF, que necesita Java.
- **Temporales:** se borran a las 3 horas, al cerrar o con el botón del menú.

## Licencia
Copyright (C) 2026 Javier Mendoza.

Pliego es software libre bajo la [GNU Affero General Public License v3.0](LICENSE) (solo esa versión) y se ofrece sin garantía. Puedes usarlo, modificarlo y compartirlo; si distribuyes una versión modificada o la ofreces a otros por red, tienes que facilitar su código con la misma licencia. Las librerías y los modelos que descarga conservan sus propias licencias; PyMuPDF también es AGPL-3.0.
