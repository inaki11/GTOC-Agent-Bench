# Almacenamiento y conservación de resultados

El HTML compacto evita expandir miles de instantáneas al analizar una ejecución.
Eso no limita el espacio ocupado durante la búsqueda. Crecen por separado el
workspace del agente, las peticiones con su contexto, las respuestas, los
candidatos, las instantáneas y las sesiones nativas. Las continuaciones conservan
copias independientes del workspace y de su evidencia; las imágenes de Docker o
Podman comparten capas, pero sus construcciones y versiones antiguas también
consumen cuota del usuario.

## Qué mostró la revisión de Dilithium

La última continuación de Codex + Sol en GTOC13 disponible en el servidor era
`20261104T014916-98180427e4ea`. No registró `ENOSPC` ni `EDQUOT`: terminó con
`Controller heartbeat lost`, después de alcanzar el límite de **40 GiB de RAM**.
No hubo `oom_kill`. La presión de memoria es una causa probable del retraso del
supervisor, no una prueba de agotamiento del disco. El workspace tenía unos
734 MiB, las peticiones 81 MiB y las instantáneas 59 MiB. Aumentar la cuota de
disco no corrige ese límite de RAM; hay que dimensionar memoria y workers por
separado. El prompt y `gtoc status --json` explicitan ahora ambos recursos.

El usuario tenía unos 15 GiB ocupados, de los cuales 9,7 GiB correspondían al
almacén de Podman y 4,6 GiB a despliegues con resultados. `quota` declaraba un
límite blando de **15 GiB** y uno duro de **40 GiB**. Rebasar el blando activa
un plazo de gracia; al expirar, el límite efectivo vuelve a ser el blando. Para
operar habitualmente cerca de 40 GiB conviene que sistemas ajuste también el
límite blando. El disco global tenía unos 234 GiB libres: ese dato por sí solo
no representa la cuota disponible para el usuario.

## Compresión durante la generación

Las nuevas peticiones se guardan desde el inicio como `request.manifest.json`
y fragmentos JSON comprimidos con gzip nivel 3 en `requests/blobs/`. Los mensajes
de `input` o `messages` y el resto del cuerpo se identifican por SHA-256. Los
contextos idénticos de turnos sucesivos comparten fragmentos dentro de la misma
ejecución; se conserva su orden y todos sus valores. El lector verifica cada
fragmento y el hash del cuerpo reconstruido. No se comparten datos entre runs.
Los cuerpos originales del cliente casi siempre
solo difieren en campos superiores como razonamiento o modalidad de servicio.
En ese caso `client_request.json` es un overlay pequeño que conserva exactamente
las diferencias respecto al cuerpo enviado. Si la conversión de protocolo
cambia todo el cuerpo se guarda un `client_request.manifest.json`, que puede
compartir los mismos mensajes sin duplicarlos.
`metadata.json` declara rutas, formato, tamaños y hash del cuerpo efectivo.

Las respuestas se escriben directamente como `response.jsonl.gz`, con flush y
sincronización periódicos durante la inferencia. Se conserva el límite original
de bytes lógicos de la traza. El lector acepta tanto JSONL antiguo como gzip,
incluidos registros completos sincronizados antes de un cierre abrupto. La
redacción se aplica **antes** de comprimir y el sello verifica los bytes
almacenados. No se omite contenido para reducir espacio ni se cambian peticiones
al modelo. Los metadatos, veredictos y el índice principal siguen en JSON legible.

Cada candidato aceptado se guarda inmediatamente como `solution.txt.gz`.
Se comprimen sus bytes originales, sin redondear números ni cambiar espacios o
saltos de línea. El juez recibe esos mismos bytes sin comprimir. El recibo
declara ruta, tamaños y hash del original; `integrity.json` sella el gzip.

```sh
gtoc inspect-request /ruta/run/requests/ID
gtoc inspect-request /ruta/run/requests/ID --client
gtoc inspect-submission /ruta/run/submissions/ID --output /ruta/candidato.txt
gzip -dc /ruta/run/requests/ID/response.jsonl.gz
```

Las lecturas y análisis siguen admitiendo los resultados antiguos. No se
reescriben sus archivos sellados. El workspace y la sesión nativa en uso no se
comprimen ni se eliminan: el agente debe poder seguir accediendo a ellos.

## Reservas de admisión y espacio real disponible

La ejecución GTOC11 `20261105T212505-631aec663bb0` se interrumpió a los
12.136,1 segundos por el antiguo límite de 2 GiB de auditoría, con unos 3,44 TB
libres. Los candidatos ocupaban 987,9 MB y las peticiones 981,5 MB: comprimir solo
el HTML posterior no podía evitarlo. Ese límite se elimina. La auditoría puede
superar su reserva estimada sin cancelar la prueba.

```yaml
hardware:
  cpus: 20
  memory_gb: 96
  gpus: none
  workspace_gb: 4
storage:
  audit_reserve_gb: 2
  minimum_free_gb: 2
```

Los 96 GiB son RAM por contenedor; no cuentan como 96 GiB de cuota de disco.
Son un ejemplo para el servidor observado, no una garantía de que cualquier
solución pueda abrir un número arbitrario de workers. Cada prueba debe declarar
los otros runs en `hardware.concurrent_with`, según la autorización de compartir
máquina. No se inicia una campaña como parte de esta revisión.

`configs/codex-gtoc13-max-8h-storage40g.yaml` recoge ese perfil con Codex + Sol/max,
suscripción ChatGPT, ocho horas y sin límite de tokens. Se deben seleccionar
perfil de autenticación y peers al preparar una campaña; crear el archivo no
inicia ninguna inferencia ni cambia las condiciones de los resultados antiguos.

Con 15 GiB de base, tres límites de 4 GiB de workspace + reservas estimadas de
2 GiB de auditoría y 2 GiB de margen común suman **35 GiB estimados**. Esto no
garantiza que tres pruebas arbitrarias quepan en 40 GiB: la auditoría no tiene
un máximo. El espacio ya usado por resultados previos cuenta en la
base: habrá que archivarlos fuera de la cuota antes de campañas sucesivas.
Las continuaciones no son repeticiones independientes y sus copias antiguas
también cuentan. No se borran ni podan imágenes o resultados automáticamente.

`storage.audit_reserve_gb` solo estima lo que necesitará la auditoría al admitir
una ejecución; no es un límite ni una reserva física. Los perfiles antiguos
con `storage.audit_gb` se aceptan como esa misma estimación, también en las
configuraciones en cola. No existe parada por `audit_budget` en el código nuevo.

El arranque guarda `storage-preflight.json` y exige margen para su workspace,
estimación de auditoría y reservas declaradas por los contenedores activos. La admisión se
serializa con el bloqueo ya existente, antes de cualquier inferencia. Cada diez
segundos se compara el espacio libre global con la cuota del usuario en Linux,
y se mide la auditoría excluyendo workspace y symlinks. `storage-status.json`
conserva ambas cifras, `audit_limit_bytes: null` y `audit_limit_enforced: false`.
Solo si se reduce el espacio realmente disponible por debajo de
`storage.minimum_free_gb` se registra `storage_pressure` con causa
`user_quota_or_disk_margin`, se cancela la ejecución y se
preservan sus resultados y presupuesto restante. Los dos JSON quedan sellados y
enlazados desde la auditoría.

El monitor no es una cuota de filesystem por run: un proceso que escriba muchos
GB entre observaciones puede agotar el margen antes del siguiente control. Para garantizar
topes estrictos frente a escrituras hostiles hacen falta cuotas de proyecto o
volúmenes limitados administrados por el servidor. Si no hay una herramienta de
cuota compatible, el preflight lo declara y usa el espacio global, sin afirmar
que conoce la cuota del usuario. Las reservas tampoco abarcan archivos que
otros procesos del usuario creen fuera del benchmark.

## Conservación local sin pérdida de evidencia

Las copias de pruebas terminadas pueden comprimirse y compartir almacenamiento
sin descartar evidencia. Se conservan instrucciones, conversaciones disponibles,
peticiones y respuestas, comandos y resultados, versiones capturadas del código,
workspace final, instalaciones, todos los candidatos con sus veredictos,
recursos, incidencias, continuaciones y sellos. La optimización conserva lo que
se capturó; no reconstruye observaciones omitidas durante la ejecución.

El 17 de noviembre de 2026 se optimizaron los archivos locales de `results/` y
`archive/` mediante dos mecanismos de APFS:

- **Compresión transparente**: 46.516 archivos conservan sus bytes lógicos y sus
  rutas. Se abren con las herramientas habituales, sin descompresión manual.
- **Clones con copia al escribir**: 17.193 copias con contenido SHA-256 idéntico
  comparten bloques físicos. Cada ruta mantiene sus propios atributos y las
  escrituras posteriores afectan únicamente a esa copia. No son enlaces duros.

Las copias físicas compartidas siguen representando los mismos archivos y
ejecuciones. Esta deduplicación de almacenamiento no elimina runs del catálogo,
no combina repeticiones y no cambia la unión de continuaciones del comparador.
Los `.tar.gz` y `.tar.zst` existentes conservan sus bytes y hashes.

### Sustitución y verificación

Cada sustitución se prepara en un archivo temporal del mismo volumen. Antes de
publicarla se verifica el SHA-256 completo y se contrastan permisos, propietario,
grupo, ACL, atributos de usuario y fechas de creación y modificación. También
se comprueba que el original no haya cambiado desde su lectura. Un intercambio
atómico publica la copia; el diario se sincroniza antes de retirar el inode
anterior. Si la comprobación falla, el original se conserva.

El inode y la fecha POSIX de cambio de metadatos (`ctime`) cambian al sustituir
el archivo. Las fechas de creación y modificación se conservan; las marcas
temporales registradas dentro de los artefactos y los sellos mantienen sus bytes.
No se reescriben los JSON para adaptarlos a la compresión.

Se seleccionaron archivos regulares de al menos 64 KiB, con más de quince
minutos sin cambios de contenido o metadatos. Representaban más del 97 % del
contenido lógico observado en el inventario. Se excluyeron las rutas protegidas
de credenciales, los enlaces simbólicos, los archivos con enlaces duros, flags
protegidos o un propietario distinto y las carpetas de runs no terminales.
Los archivos pequeños permanecen presentes. Otros 150 archivos se conservaron
sin sustitución porque no se podían reproducir exactamente sus atributos de
macOS. No se ejecutó código ni se deserializaron objetos de los agentes.

Al terminar se volvieron a leer los **63.709 archivos optimizados** desde sus
rutas originales y todos sus hashes coincidieron. Se comprobó la presencia y
tamaño de las **67.197 rutas seleccionadas**, así como la igualdad de las
entradas canónicas del comparador. Una generación independiente del informe de
ocho horas reprodujo las **35 evaluaciones** del informe vigente: puntuaciones,
consumo, candidatos, curvas y estados idénticos. Esta comprobación no modificó
el informe vigente ni realizó llamadas a modelos.

### Espacio observado y registros de la operación

La primera medición situaba el conjunto en unos 155 GiB. Tras la operación:

| Medida | GiB |
| --- | ---: |
| `results/`, espacio asignado según `du` | 99,57 |
| `archive/`, espacio asignado según `du` | 20,48 |
| Total de ambos directorios según `du` | 120,05 |
| Aumento observado del espacio libre del volumen | 32,73 |

El tamaño lógico de los contenidos no disminuyó. `du` puede contar varias veces
los bloques que comparten los clones; la variación de espacio libre del volumen
también puede incluir actividad concurrente ajena a la operación. Estas medidas
no son intercambiables ni permiten atribuir exactamente toda la variación del
volumen al benchmark.

Los registros privados de esta operación se conservan en
[`results/archive/storage-optimization-20261117/`](../results/archive/storage-optimization-20261117/README.md),
fuera de Git. Una copia nueva del repositorio no incluye esos artefactos:

- [`verification.json`](../results/archive/storage-optimization-20261117/verification.json):
  verificación final de bytes, rutas, entradas canónicas y espacio.
- [`comparison-verification.json`](../results/archive/storage-optimization-20261117/comparison-verification.json):
  campos comparados y equivalencia de las 35 evaluaciones.
- [`check-results.json`](../results/archive/storage-optimization-20261117/check-results.json):
  pruebas sintéticas de independencia al escribir y rechazo de corrupción,
  cambios concurrentes y recorrido de enlaces.
- `before.json`, `inventory.jsonl.gz`, los diarios `changes.jsonl` y las carpetas
  `retry/` y `attributes/`: inventario, sustituciones y casos preservados.

### Consulta, exportación y alcance

Los informes y herramientas leen las mismas rutas. La compresión transparente y
los bloques compartidos son propiedades del volumen APFS de este Mac; no son un
nuevo formato del benchmark ni una copia de seguridad adicional independiente.
Una exportación mediante lectura normal conserva los bytes y puede ocupar más
espacio en otro filesystem. En macOS, para producir una copia independiente sin
compresión APFS, usando un destino que no exista:

```sh
ditto --nohfsCompression --nopreserveHFSCompression --noclone ORIGEN DESTINO_NUEVO
```

Los archivos `.tar.gz` y `.tar.zst` siguen siendo portables. Esta fue una operación
manual sobre copias locales: no cambió el runner ni la política de generación de
evidencia, no actuó sobre servidores y no añadió una tarea automática. Los
scripts conservados son registros de una operación completada; una nueva
optimización debe crear su propio inventario y diario, preservando los anteriores.

## Compactación después de una recogida

En el Mac del benchmark, ejecutar desde `bench` al terminar cada recogida. La
carpeta de resultados debe contener `verification/` con los recibos de los
paquetes verificados en origen y en local.

```sh
.venv/bin/python scripts/compact_results.py run \
  --ledger results/RECOGIDA/compaction.json results/RECOGIDA
```

El comando usa el almacén local de bloques de `archive/compact-local-20261201`.
Verifica cada miembro al reconstruir el TAR, regenera el informe con los datos
locales y compara sus CSV antes de retirar las copias redundantes. El recibo
`compaction.json` indica el identificador de cada paquete para restaurarlo con
`recover.py tar`. El informe actualizado queda en `analysis/comparisons/current`.

También se pueden ejecutar las fases `prepare` y `finalize` por separado con el
mismo recibo. `prepare` incorpora y verifica los paquetes. `finalize` comprueba
el informe, retira las copias redundantes y publica el resultado.
