# Voltio · Diagnóstico visual de batería Android

Aplicación local para un Android autorizado por ADB. Registra una descarga de ~100 % a 15–20 %, compara sus estadísticas y conserva un historial de ciclos con gráficas y recomendaciones. No cambia ajustes del teléfono.

## Requisitos

- Android con depuración USB activada y la autorización ADB aceptada en **cada computador**.
- Python 3.9+ y `adb` (Android Platform Tools) instalados en el computador; para la opción de contenedor, Docker y Docker Compose.
- Un puerto local 8080 libre.

Los datos de cada computador quedan en `data/` dentro de su propia copia del proyecto; **no se suben a Git** ni se envían a terceros. La carpeta `data/` se excluye mediante `.gitignore`. Para analizar el mismo ciclo entre dos computadores tendrías que copiar sus capturas manualmente; es más sencillo iniciar y finalizar cada ciclo en un mismo equipo.

## Instalación en otro computador

```bash
git clone https://github.com/dafepp/voltio.git
cd voltio
adb devices -l
```

El comando `adb devices -l` debe mostrar el teléfono como `device`, no `unauthorized`. Desbloquéalo y acepta la huella RSA cuando aparezca el aviso. Si no hay teléfono conectado, el panel también mostrará cómo continuar.

Para **subir cambios** desde otro computador, genera en ese equipo una clave SSH propia y agrégala en GitHub a `dafepp/voltio` como *Deploy key* con **Allow write access**. Configura un alias `github-voltio` en su `~/.ssh/config` que apunte a `github.com` y a esa clave, y cambia el remoto de ese clon con `git remote set-url origin git@github-voltio:dafepp/voltio.git`. Este alias no modifica la configuración de Bitbucket ni otras claves de GitHub.

### Docker Compose en Linux

```bash
docker compose up --build -d
```

Abre **http://127.0.0.1:8080**. El contenedor utiliza `network_mode: host` para hablar con el servidor ADB del Linux anfitrión en `127.0.0.1:5037` y solo expone el panel en la interfaz local. No necesita acceso directo a `/dev/bus/usb`.

Si tu usuario no tiene UID/GID 1000, usa `LOCAL_UID=$(id -u) LOCAL_GID=$(id -g) docker compose up --build -d` para conservar la propiedad de los informes. Para ver logs: `docker compose logs -f voltio`. Para detenerlo: `docker compose down`.

### Ejecución directa (Linux, macOS o Windows)

```bash
python3 server.py
```

Abre **http://127.0.0.1:8080**. En Windows también puedes usar `py -3 server.py`; asegúrate de que `adb` esté en `PATH`. Esta opción es útil si Docker no comparte el servidor ADB del anfitrión (por ejemplo, en macOS o Windows). Solo necesita la biblioteca estándar de Python.

## Flujo de medición

1. Carga al 100 %. Conecta temporalmente por ADB, pulsa **Iniciar diagnóstico** y desconecta al terminar. El ciclo activo sobrevive a reinicios del servidor.
2. Usa el móvil normalmente, sin recargas intermedias. Apunta cualquier caída inusual.
3. Al 15–20 %, conecta brevemente por ADB y pulsa **Registrar final y comparar** antes de volver a cargar. Podrás consultar los ciclos guardados y comparar tendencias.

### Si el inicio y el final son en computadores distintos

1. En el PC del trabajo, después de **Iniciar diagnóstico** al 100 %, pulsa **Exportar inicio**. Guarda el archivo `voltio-inicio.zip`.
2. Lleva ese ZIP al PC de casa por el medio que prefieras (memoria USB o tu almacenamiento privado). En su panel, pulsa **Importar inicio** y selecciona el archivo. El ciclo aparecerá como activo sin necesidad de volver a estar al 100 %.
3. Cuando el **mismo teléfono** alcance el 15–20 %, conéctalo al PC de casa y pulsa **Registrar final y comparar**. El informe y el ciclo completo quedan guardados en casa.

El ZIP contiene el historial y detalles de uso del teléfono: mantenlo privado y elimínalo del medio de transferencia cuando ya no lo necesites. El ciclo original seguirá apareciendo activo en el PC del trabajo; puedes pulsar **Descartar ciclo de esta PC** allí después de importarlo en casa. Esto transfiere el inicio una vez, **no sincroniza automáticamente ambos historiales**. Para una sincronización continua necesitarías compartir la carpeta `data/` mediante una herramienta como Syncthing, evitando ejecutar diagnósticos simultáneos en las dos PC.

Android puede reiniciar `batterystats` al desconectar después del 100 %. El comparador lo detecta si ocurre dentro de 30 minutos de la primera captura y utiliza los contadores posteriores, indicándolo en el informe. Si ocurre mucho después, rechaza el ciclo en vez de inventar resultados.

Cada captura genera `INFORME.md`, `LINEA_TIEMPO.md`, `LINEA_TIEMPO.csv` y registros originales. La segunda genera `COMPARACION.md`. Los registros pueden contener detalles privados de uso y nombres de aplicaciones. Las cifras por aplicación son estimaciones; la gráfica de autonomía **no mide directamente la capacidad física de la batería**.

## Pruebas

```bash
python3 -m unittest -v test_diagnostico_bateria test_server
```
