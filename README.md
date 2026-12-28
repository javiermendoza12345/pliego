# Pliego

Suite PDF local y original. Los documentos se procesan en este equipo; el servidor solo escucha en `127.0.0.1`.

## Qué hace
36 herramientas: unir, dividir, organizar, editar marcadores, comprimir (también hasta un tamaño exacto), OCR, convertir desde y hacia Office, imágenes, web y PDF/A, editar, formularios, marcas de agua, traducir, resumir, firmar, cifrar, censurar, quitar datos ocultos y comparar.

- **Continuar con:** el resultado de una herramienta pasa a la siguiente sin descargarlo.
- **Cancelar:** cualquier trabajo en marcha o en cola.
- **Flujos automáticos:** guarda una cadena de herramientas y repítela.
- **Carpetas vigiladas:** a cada archivo nuevo se le aplica un flujo. El resultado va a `Pliego - Listos` y el original no se toca.

## Instalación (Windows, Python 3.13)
Doble clic en `Instalar Pliego.cmd`. Instala los componentes y crea los accesos directos del escritorio y del menú Inicio. Para crear solo los accesos: `powershell -ExecutionPolicy Bypass -File instalar.ps1 -SoloIconos`.

## Uso
Abre **Pliego** desde el escritorio. Se abre en su propia ventana y sigue funcionando al cerrarla, para atender las carpetas vigiladas; para salir del todo, usa «Cerrar Pliego» en el menú. `Iniciar Pliego.cmd` hace lo mismo con una consola visible. Otro puerto: `.venv\Scripts\python.exe app.py 9000`.

## Pruebas
```powershell
.venv\Scripts\python.exe tests\test_engine.py
.venv\Scripts\python.exe tests\test_app.py
```
`test_engine.py --online` añade traducción, web, veraPDF e IA local. También acepta nombres de pruebas sueltas, como `t_ocr`.

## Código
- `engine.py`: operaciones y catálogo de herramientas; la interfaz se genera a partir de él.
- `workers.py`: procesos de trabajo que se pueden cancelar.
- `watch.py`: carpetas vigiladas. `local_ai.py`: modelo de IA. `verapdf.py`: validación PDF/A.
- `app.py`: servidor y API. `static/`: interfaz sin dependencias.
- `data/` (no se sube): modelos, flujos, carpetas vigiladas y `pliego.log`.

## Notas
- **Internet:** solo se usa en «Web a PDF» y para descargar, la primera vez, los modelos de idioma (100 MB por par), la IA local (1,5 GB) y veraPDF (12 MB). Los documentos nunca salen del equipo.
- **IA local:** Qwen2.5-1.5B-Instruct (Apache 2.0). Necesita unos 2 GB de memoria libre. Es un modelo pequeño: comete errores, así que revisa lo que escribe.
- **Censurar:** la detección automática busca formatos conocidos; revisa siempre el resultado.
- **Office a PDF:** sin LibreOffice se conserva el contenido, pero el diseño complejo se simplifica (en Excel y PowerPoint no salen gráficos). Si LibreOffice está instalado, se usa solo, y «Ajustar al ancho de la página» evita que las hojas anchas de Excel se partan.
- **Certificado propio:** detecta cambios en el documento, pero no acredita identidad ante terceros.
- **PDF/A:** se generan los metadatos y el perfil de color de PDF/A-2b; «Comprobar PDF/A» lo valida con veraPDF, que necesita Java.
- **Temporales:** se borran a las 3 horas, al cerrar o con el botón del menú.
- **Licencias:** PyMuPDF es AGPL. No afecta al uso personal; tenlo en cuenta si distribuyes la app o la ofreces como servicio.
