# Informe comparativo automático

El comando `gtoc compare` reconstruye el informe interactivo, las estadísticas,
las tablas y los datos de comparación desde manifiestos, resúmenes y eventos confirmados. No ejecuta
código del agente, no abre sus sesiones ni consulta APIs de modelos. El análisis
se realiza en el host y no consume cuota de inferencia.

```sh
uv run gtoc compare \
  --results results \
  --problem gtoc12 \
  --wall-seconds 28800 \
  --output analysis/comparisons/current
```

El informe se abre en `analysis/comparisons/current/index.html`. Sin filtros
de problema o presupuesto se generan paneles separados para cada problema,
presupuesto temporal original y límite de tokens. **Todos los pares del mismo
problema y presupuesto se comparan juntos**, incluidas ejecuciones con distintas
políticas de pausas y cambios de recursos. Esas condiciones se conservan como
metadatos; no separan las gráficas. El tiempo es el activo registrado por cada
ejecución: `provider_wait` excluye esperas con el contenedor congelado, mientras
que `continuous_wall` puede consumir ese tiempo. La comparación es descriptiva.

Para generar GTOC 12 y GTOC 13 juntos con ocho horas:

```sh
uv run gtoc compare --wall-seconds 28800
```

Toda la generación es código Python local sobre las entradas guardadas y la
plantilla fija. No requiere credenciales, sesiones de agentes, acceso a modelos
ni explicaciones redactadas por un LLM. Tras instalar las dependencias, también
funciona con `uv run --offline ...`. El informe ya no usa matplotlib: las gráficas
se dibujan en el propio HTML.

Por defecto se seleccionan
evaluaciones iniciadas y finalizadas con al menos 3.600 segundos asignados;
`--min-wall-seconds 0` permite incluir presupuestos menores. Se buscan también
ejecuciones extraídas en carpetas `archive/runs`; se deduplican por sus hashes
igual que las demás. Los intentos de preparación archivados por separado y los
interiores de las runs no se recorren. Los archivos comprimidos deben extraerse
antes de poder incorporarlos al informe.

`gtoc analyze` y el cierre del experimento siguen generando las vistas
individuales. `gtoc compare` actualiza el informe colectivo con un comando;
no instala un servicio de vigilancia ni añade trabajo de gráficas al cierre
crítico de un contenedor.

## Configuración de la presentación

[`analysis/report.yaml`](../analysis/report.yaml) decide qué se muestra, sin
cambiar ninguna puntuación, consumo ni precio. Se puede elegir otro archivo con
`--report-config RUTA`.

- `primary_agents` determina los agentes del selector y de las gráficas.
  La configuración incluye Claude Code, Codex y Antigravity. Las pruebas de
  SWE-agent siguen disponibles en las descargas de **Metodología y datos**.
- `excluded_models`: modelos que no aparecen en ninguna tabla, gráfica ni CSV
  (Gemini 3.8 Flash y Gemini 4 Hydrogen). La exclusión de una familia cubre
  sus variantes de razonamiento. Sus runs se conservan y figuran en **Excluded runs**.
- `series_order` fija el orden del selector, incluso para modelos sin runs.
  Los modelos sin observaciones aparecen deshabilitados y quedan fuera de las métricas.
- `hidden_by_default` identifica los modelos adicionales. Activa o retira
  GPT-6 Luna y Gemini 4 Argon desde **Modelos adicionales**, dentro del selector. El navegador
  recuerda esta selección.
- `awaiting_continuation` registra las runs apartadas por un corte del proveedor
  y su motivo. Al finalizar la cadena con el presupuesto original, el generador
  vuelve a incluirla como una sola evaluación.
- `agent_names` y `model_names`: nombres legibles.

## Estructura del informe

El informe se presenta en inglés. La cabecera reúne **Overview**, las ediciones y
**Methods and data**. GTOC X aparece antes de GTOC 11 y figura en construcción.
**Select models** abre un selector global
con búsqueda y un grupo por proveedor. Puedes elegir pares individuales, un
proveedor entero o los resultados de la búsqueda. El navegador recuerda la selección.

- El **resumen** empieza con el índice respecto a los ganadores oficiales en
  barras verticales. El asterisco despliega el efecto de las entregas tempranas
  en la puntuación histórica. El gráfico indica el límite de tiempo para cada intento de un par
  agente–modelo por edición. El benchmark detiene al agente al agotarlo.
  Las continuaciones usan el tiempo restante. Dentro de la gráfica,
  **Show scores by edition** muestra los resultados de cada GTOC y **Show overall
  index** recupera la vista inicial. La exportación SVG recoge la vista seleccionada.
  Le sigue la frontera de Pareto, con el eje de coste hasta 400 USD por run y
  el porcentaje del ganador hasta el 150 %, ampliable si se supera. La matriz muestra, para cada edición, los
  porcentajes del ganador y los puestos históricos que corresponden a la
  puntuación media y a la mejor run. A continuación aparecen las clasificaciones
  de los diez primeros equipos con los modelos seleccionados y la gráfica de tokens.
  Cada barra vertical apila entrada sin lectura de caché, entrada leída de caché
  y salida, con el total encima. Los tokens conocidos sin categoría se muestran
  en gris. Cada categoría con consumo ocupa al menos 3 px. La barra conserva
  la altura del total siempre que quepan esos mínimos. El pie
  recoge los tokens y el coste equivalente conocidos de todas las runs incluidas.
- El **resumen de cada problema** indica el límite de tiempo. La primera tabla
  muestra la puntuación media en las unidades de la edición y como porcentaje
  del ganador histórico. También reúne puestos históricos, evaluaciones del
  validador y consumo por run. Al pulsar un par se abre su explorador de runs.
- La **clasificación histórica** sitúa a los modelos seleccionados entre los
  veinte primeros equipos por puntuación original y muestra el porcentaje del
  ganador. Para cada par agente–modelo se usa la puntuación media. Los modelos
  que quedan por debajo del corte figuran con su puesto real. El fondo identifica
  al proveedor.
- En **Progreso**, el selector **Tiempo · Tokens · Coste** cambia el eje horizontal
  de la curva media. Los tres ejes se abren en escala logarítmica, también en las
  runs individuales. Desmarca **Escala logarítmica** para verlos en escala lineal
  hasta que vuelvas a abrir el informe. La línea discontinua marca la puntuación oficial del equipo
  ganador con su nombre y su emblema. También aparece en el Pareto de esa
  edición y en las curvas individuales. La exportación SVG recoge el eje visible.
  El Pareto muestra un punto por par. Su altura es la media de los máximos de
  todas sus runs. Su coste API medio se calcula sobre las runs con importe
  conocido. Al señalar el punto se ve cuántas tienen coste y si este es parcial.
- **Explorar runs individuales por modelo** está plegado al abrir el informe.
  Al elegir un par se muestra cada trayectoria con sus hitos, envíos,
  continuaciones y enlaces a la auditoría.
- **Actividad durante la prueba** cierra cada edición con el reparto del
  tiempo activo, la duración de los intervalos y las evaluaciones con mejora.
  El desplegable **Categorías y cobertura por agente** detalla las mediciones.

Todas las gráficas tienen tooltip, se adaptan al ancho de la ventana y al modo
oscuro, y se descargan como SVG. En las pestañas de cada edición, al pulsar una gráfica o **Enlarge**,
se abre en el centro de la pantalla con sus datos interactivos. Se cierra con
**Escape**, con **Cerrar** o al pulsar fuera de la ventana. El único JavaScript es un script fijo autorizado
por su hash en la política de contenido; los datos viajan en un bloque JSON no
ejecutable, no se descarga nada y no se ejecuta contenido de los agentes.

## Estadísticas

La puntuación de una run es su máxima solución válida. La media y la
**desviación estándar muestral** se calculan entre runs independientes; con una
sola run la dispersión queda como desconocida, no como cero. Las gráficas de
progreso muestran una curva media por par. El explorador permite consultar las
trayectorias individuales de ese par.

Si un modelo con el mismo esfuerzo de razonamiento se ha ejecutado con al menos
dos harness distintos, las descargas incluyen la media de los máximos de cada
harness, su n y la desviación estándar muestral. Cada versión tiene su propia
fila. Las continuaciones y copias cuentan una sola vez.

Con n=1 la media coincide con ese único máximo y no se estima dispersión. Las
interrupciones aportan el máximo observado y se identifican con su tiempo activo;
los cierres recuperados también quedan marcados. No se promedian todos los
candidatos de una ejecución ni se combinan las medias de distintos harness.
Los datos se exportan automáticamente en `harnesses.csv` y en
`panels[].harness_comparisons` de `comparison.json`. El CSV conserva sus
cabeceras cuando no hay modelos comparables.

Una versión distinta del agente o un esfuerzo de razonamiento distinto forman
series diferentes. Las condiciones de máquina, proveedor, imagen y recuperación
se conservan en cada evaluación; una comparación que las mezcle es descriptiva,
no una atribución causal al modelo ni al agente por separado.
Los iconos y colores identifican al proveedor del modelo. OpenAI usa negro
(`#1F1F1F`), Anthropic terracota (`#CC785C`) y Google azul (`#4285F4`).
En modo oscuro OpenAI usa gris claro para mantener el contraste. El trazo
distingue las curvas de modelos del mismo proveedor. En la gráfica de
componentes el color de la barra identifica a la edición y el icono al proveedor.

En Pareto, el cuadrante favorable abarca la mitad superior del eje de
puntuación y la mitad izquierda del eje de coste. Cada Pareto se abre con el
eje de coste en escala logarítmica. El botón **Eje X logarítmico** permite volver
a la escala lineal y ver también los costes de cero.
Cada punto lleva el icono del agente y el nombre del modelo. La leyenda inferior
identifica los agentes visibles y se incluye en el SVG descargado.
La frontera enlaza los puntos no dominados de la selección. Los gráficos SVG
incorporan la firma orbital propia de GTOC-Bench y se pueden abrir por separado.

Bajo cada gráfica se indican los pares sin curva en ese eje y el motivo, y
`coverage.csv` detalla la disponibilidad por par y eje. Los valores con consumo
parcialmente conocido llevan `≈` en las tablas. La tarifa ausente no se convierte en coste cero.
Si solo algunas repeticiones de un par tienen datos para un eje, se representan
esas repeticiones con su `n` y el total explícitos; las otras siguen presentes en
los ejes que sí permiten construir. Los motivos y las marcas de consumo parcial
se calculan desde los registros, sin intervención de un agente.

Las curvas son funciones escalonadas: el instante de un candidato es su
**recepción**, aunque su validación termine después. Un veredicto tardío
reconciliado sustituye al provisional del mismo envío; no añade una muestra.
Antes de la primera solución válida se usa el cero de referencia, conservando
por separado si existió alguna solución válida. Las evaluaciones sin solución
no desaparecen de la media.

Para una repetición que termina por presupuesto, salida voluntaria o fallo del
agente, la curva temporal mantiene el último máximo hasta el tiempo asignado.
Una interrupción de infraestructura sin resolver se detiene en el tiempo
observado. La media de un par utiliza el **horizonte común observado de las
repeticiones con datos para ese eje**, manteniendo n fijo para evitar cambios de población a mitad
de la gráfica. En el explorador, cada curva individual llega hasta el horizonte
de su propia run.

Las curvas por tokens y dólares terminan donde hay consumo registrado; no se
extrapolan a un presupuesto arbitrario mayor. Caché leída y razonamiento ya
forman parte de entrada y salida, respectivamente, y no se suman otra vez. El
desglose por run (`token_breakdown`) suma, por observación, la entrada, la parte
leída de caché, la salida y la parte de razonamiento declarada. Las
actualizaciones nativas de Claude que repiten las lecturas de caché de una
respuesta sin nueva entrada no las suman de nuevo. Claude no declara el
razonamiento por separado: su parte queda en cero dentro de la salida.
Una petición en vuelo puede no estar contabilizada al recibir un candidato.
El informe conserva consumo pendiente, desconocido, parcial y reportado por
un puente sin verificación upstream.

## Continuaciones y copias

Una evaluación lógica se identifica por el `run_id` de su raíz. Todas sus
continuaciones se concatenan automáticamente, incluso si sus presupuestos
restantes son inferiores al filtro temporal. Se suman tiempo activo, tokens
y dólares anteriores; los huecos sin ejecución no consumen el eje temporal.
Las curvas resultantes son continuas y cada cadena cuenta **una sola vez**.

Si después se autorizó una ampliación explícita de tiempo para investigación,
el informe conserva el resultado y los tramos previos con el presupuesto
original, y excluye la ampliación y sus descendientes. La exclusión se registra
en `comparison.json` y se indica en el detalle de la evaluación.

Se guarda una representación unida estable en `evaluations/<root_run_id>.json`.
Este es el registro derivado que utiliza el comparador; no es necesario juntar
manualmente los directorios. Los segmentos originales, los motivos de corte,
el tipo de recuperación y los hashes de procedencia permanecen disponibles.
Así no se falsifica una ejecución continua cuando hubo restauración de archivos
sin conversación nativa, cambios de imagen o una pausa de varias horas.

Las copias del mismo run se excluyen tras comprobar que manifiesto, resumen,
eventos y metadatos de continuación tienen los mismos hashes. Copias
incompatibles, padres ausentes, ramas, ciclos, desfases de presupuesto o un sello
parental que no coincide producen un error explícito. Una bifurcación que
reutiliza trabajo previo no se cuenta como dos repeticiones independientes.

El análisis registra hashes de sus entradas canónicas y contrasta los sellos
parentales declarados. No vuelve a leer todos los blobs del workspace para
verificar una auditoría de integridad completa en cada regeneración.

## Cierre fallido con el presupuesto agotado

Una carpeta con manifiesto pero sin resumen final aparece explícitamente entre
las exclusiones. El estado `finalizing` por sí solo no permite incorporarla ni
dar por terminado un proceso que podría seguir vivo.

Después de comprobar que los procesos están detenidos, el operador puede guardar
un registro `results/comparison-recoveries/<run_id>.json`, fuera de los archivos
originales. El registro contiene `schema_version: 1`, `kind: comparison_recovery`,
`run_id`, `run_path` relativo a `results`, `processes_stopped: true`, una nota
explicativa y los SHA-256 de `manifest.json`, `status.json` y `events.jsonl` en
`source_sha256`. En `evidence` se conservan referencias relativas con `role`,
`path` y `sha256`; son obligatorios `stop_confirmation` y `best_revalidation`.
La confirmación de parada es una comprobación del operador respaldada por la
evidencia referenciada, no una deducción a partir de un estado antiguo.

Esta recuperación admite presupuestos temporales agotados: contrasta el estado
con los eventos de inicio, cancelación por tiempo y salida del agente. Reconstruye
tokens y veredictos desde el registro y comprueba la revalidación independiente
de la mejor solución con la misma imagen y los mismos bytes. Rechaza cambios de
hash, rutas fuera de `results` y enlaces simbólicos. No ejecuta código del agente.

La evaluación recuperada participa en las curvas y tablas con la marca
**cierre recuperado**. Cuenta como ejecución terminada por tiempo, conservando
que falló la finalización y que faltan el resumen y el sello originales. No se
crean sustitutos de esos archivos. Las interrupciones por proveedor conservan
su horizonte observado hasta que se incorpore una continuación terminada.

## Plantilla de precios

La plantilla editable es [`analysis/prices.yaml`](../analysis/prices.yaml), en
USD por millón de tokens. Se puede seleccionar otra con `--prices RUTA`.
Al cambiar tarifas se actualiza `as_of`; cada informe guarda una copia JSON y
el hash SHA-256 del YAML utilizado. La regeneración no descarga tarifas ni
edita el consumo original. Para conservar un análisis fechado, se selecciona
un directorio de salida nuevo en vez de sobrescribir `current`.

La plantilla inicial del **2 de noviembre de 2026**, ampliada el **4 de noviembre**
con Luna y el **5 de noviembre** con Fable 5.1 y Argon, contiene tarifas estándar
de entrada, lectura de caché, escritura corta/larga y salida, y los recargos de
contexto largo por petición cuando corresponden. Fuentes:

- [GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol),
  [GPT-6.1 Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra) y
  [GPT-6 Astra](https://developers.openai.com/api/docs/models/gpt-6-astra) y
  [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna).
- [Tarifas de Claude](https://platform.claude.com/docs/en/about-claude/pricing).
- [Fable 5.1](https://platform.claude.com/docs/en/models/fable-5-1/overview).
- [Tarifas de Gemini Flash](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash).
- [Tarifas de Argon](https://aistudio.google.com/docs/pricing#gemini-4-argon), con
  la promoción vigente hasta el 30 de noviembre de 2026. Los alias de Antigravity
  expresan una equivalencia de precio, sin acreditar la identidad upstream.

La duración de caché distingue las escrituras nativas de Claude de cinco
minutos y una hora y las de OpenAI de 30 minutos y 12 horas. Las observaciones repetidas del mismo mensaje y la
reconciliación acumulada final no se cobran dos veces. Para una escritura sin
duración explícita se aplica la tarifa predeterminada y se indica la hipótesis.
Los nombres de modelos del puente Antigravity se relacionan explícitamente
con el modelo público mediante `aliases`; esto no acredita el modelo upstream.

Los importes son **equivalentes API**, incluso cuando la prueba usó suscripción.
El explorador permite desplegar el coste de cada run y ver los tokens valorados
y el importe en USD de cada categoría. Las tarifas por millón están en
«Metodología y datos». En Claude, la entrada total suma entrada ordinaria,
lecturas y escrituras de caché. En el cliente nativo de Codex se conoce la
entrada total y la leída de caché. Al faltar el contador de escrituras, el
informe aplica la tarifa ordinaria al resto y señala la estimación.

Si Chat Completions o Responses omite las lecturas de caché, la observación registra
`cached_input_tokens: null`. El informe cuenta esa entrada en
`input_with_unknown_cache_tokens` y la valora a tarifa ordinaria como estimación.
El porcentaje de caché queda indeterminado cuando parte de la entrada carece de
desglose. Los registros anteriores de Chat Completions se interpretan con el
detalle original cuando lo conservan.

En `runs.csv`, las columnas `priced_*_tokens` cuentan tokens valorados y las
columnas de categoría `*_usd` suman el `known_usd` de la run, incluidos los
multiplicadores por contexto de cada petición. Un importe parcial conserva
solo la parte valorada. Una run sin importe disponible deja las columnas de
coste vacías y se excluye del denominador de la media de coste.

No son facturas ni representan un coste real cero de Ollama o suscripciones.
Se excluyen hardware, impuestos, herramientas facturadas y almacenamiento de
caché. Una tarifa ausente no vale cero: se declara desconocida. Una observación
parcial contribuye solo con el uso conocido. Si no se puede calcular ningún
coste, la curva de precio del par queda no disponible. Se rechaza una plantilla
cuya fecha supere la validez de una tarifa promocional declarada.

## Tabla histórica

Se utiliza el leaderboard oficial final congelado del problema, almacenado en
`references/leaderboards/<problem>/official-final.json`. `--leaderboards` permite
seleccionar otro directorio de referencias del mismo formato. Las filas de
agentes se destacan y se intercalan por puntuación con las filas humanas.

Para cada par se muestran la posición de su media de máximos y la de su mejor
evaluación. Ambas se calculan **contra los equipos históricos exclusivamente**:

```text
puesto(score) = 1 + número de equipos históricos con score estrictamente superior
```

Los agentes no desplazan a otros agentes ni alteran las posiciones oficiales.
Un empate numérico no cuenta como superior. El informe mantiene la procedencia
de la tabla y declara la comparación contextual cuando las funciones objetivo
difieren. En GTOC 12 el benchmark usa masa sin coeficientes competitivos y el
histórico conserva puntuaciones ponderadas: la inserción numérica sigue
disponible, pero no es una equivalencia de objetivos o recursos.

## Archivos producidos y comprobaciones

```text
index.html                 informe interactivo (pestañas, tablas y gráficas)
comparison.json            datos, estadísticas, políticas, configuración y procedencia
prices.json                copia exacta de los valores y hash de la plantilla
summary.csv                por par: medias, SD, mejor, puestos, tokens por tipo y coste
runs.csv                   por run: mejor, hitos, envíos, tiempo hasta la mejor, tokens y coste
harnesses.csv              media y SD por modelo/harness, n, versiones y duración
coverage.csv               disponibilidad por par y eje, n y motivos de ausencia
progress.csv               todos los candidatos con ejes acumulados de la cadena
curves.csv                 media y SD en cada punto de las curvas
evaluations/<root_id>.json  cada evaluación lógica unida
```

Las regresiones cubren cadenas de tres segmentos, copias, ramas, ciclos,
padres ausentes, offsets, reconciliación de veredictos, SD muestral, horizontes
comunes, precios con caché y contexto largo, repetición de mensajes nativos,
reconciliación acumulada, repricing sin modificar las fuentes e independencia
del puesto histórico frente a otras filas agénticas. Una prueba CLI genera
el HTML y los CSV con las conexiones de red bloqueadas y sin API keys; comprueba
que las entradas no cambian, que el único script coincide con su hash, que los
datos no pueden cerrar su bloque y que los otros agentes quedan como secundarios
con el color de su modelo. Otras pruebas cubren la exclusión de modelos por
configuración y el desglose de tokens sin doble conteo de la caché. Las
regresiones verifican que las políticas temporales y cambios de RAM comparten panel, que una tarifa
ausente siempre se explica y que las repeticiones utilizables no desaparecen.
La comparación de harness cubre n desiguales, continuaciones y copias, versiones,
filtros por modelo/razonamiento/presupuesto y exportación sin red.

### Ejecuciones descartadas por infraestructura

`results/disqualified-runs.json` registra decisiones del operador separadas de
los artefactos sellados. Cada entrada identifica una ejecución por ID y por los
SHA-256 de su manifiesto y resumen, y explica el motivo. `gtoc compare` verifica
esas huellas y excluye todas las copias y las continuaciones derivadas del estado
descartado. Conserva el motivo en las exclusiones del informe. La ausencia de
soluciones o una puntuación baja por sí solas no provocan una descalificación.

Si el validador estaba bloqueado desde el arranque, se repite con conversación y
workspace limpios y el presupuesto original. Si el fallo comenzó al crear un
tramo, se restaura el checkpoint sellado anterior al fallo, con su presupuesto
restante. No se heredan código, optimizaciones ni conversación producidos durante
el intervalo descartado. Los artefactos y el consumo de ese intervalo se conservan
para auditar el coste del software, separados de las métricas del modelo.

## Evaluaciones del validador y actividad

Una evaluación es un envío admitido por el controlador. El informe cuenta una vez
cada identificador dentro de su tramo. Un veredicto tardío sustituye al anterior.
El denominador del porcentaje de válidas incluye inválidas, errores, envíos sin
verificar y admisiones sin veredicto. Las solicitudes rechazadas antes de la
admisión y los controles de arranque quedan fuera. Con cero envíos el porcentaje
queda vacío. **Evaluaciones / run** divide los envíos admitidos del par entre
todas sus ejecuciones independientes en esa edición y presupuesto, incluidas
las que hicieron cero envíos. Una ejecución con continuaciones cuenta una vez.
El porcentaje de válidas divide las válidas totales entre las admisiones totales.

**Con mejora** divide los envíos válidos que superaron el máximo anterior de
su propia run entre todos los envíos admitidos. El máximo inicial es cero y
se conserva al reanudar. Una puntuación igual al récord aporta una admisión.
El gráfico usa ese mismo cociente dentro de cada décima del presupuesto
original, sumando los envíos de todas las runs del par por su hora de recepción.
Un intervalo con envíos y ninguna mejora vale 0 %. Un intervalo vacío deja un
hueco. Los recuentos por intervalo están en `activity.csv` en las columnas
`admissions` e `improvements`, repetidos para cada métrica de duración.

El reloj activo une las continuaciones y recorta al presupuesto original. Para
las duraciones se usan parejas de comienzo y fin con el mismo identificador.
Claude Code comunica la duración de cada bloque en `thinking_duration_ms`; el
informe sitúa el final al recibir el bloque. Antigravity aporta pasos THINKING
del SDK. El gateway mide la apertura y cierre de bloques de razonamiento
del stream del proveedor y conserva los intervalos en los metadatos de la petición.
Para runs antiguas los recupera del stream local cuando está disponible. Los
avisos de entrega de elementos de razonamiento de Codex nativo pueden llegar
juntos al recibir el resultado. Por eso quedan fuera del cronómetro. La ventana
de una petición al gateway o de un mensaje en el stream de Claude también puede
incluir razonamiento sin desglose, transporte, generación de texto y herramientas. Los tiempos son
observaciones del cliente y pueden verse afectados por el buffering.

Los comandos se miden desde el inicio de la llamada hasta su retorno. Esto
incluye esperas del shell. Los procesos iniciados en segundo plano pueden
seguir activos tras el retorno. Las fases del validador se miden en el reloj del
controlador. En los registros antiguos se usa el intervalo entre admisión y
veredicto, que incluye el transporte. `activity_sources` por tramo identifica las
fuentes utilizadas. Los intervalos abiertos carecen de duración confirmada.
Si la copia local principal es compacta, el generador puede recuperar trazas
de otra copia de la misma run con los mismos hashes canónicos. Comprueba el
SHA-256 del archivo adicional contra el sello y registra su procedencia en
`activity_artifact_copies`. Cada archivo se utiliza una sola vez. OpenHands
empareja las llamadas de terminal con sus observaciones. En las nuevas
ejecuciones SWE-agent y mini-SWE-agent registran el comienzo y el fin de cada
llamada al entorno de ejecución.

Si los originales solo están en un archivo TAR local, se pueden recuperar las
trazas antes de generar el informe de cualquier edición.

```sh
uv run gtoc restore-activity RUTA_DE_LA_RUN COPIA.tar.zst --prefix run
uv run gtoc compare --wall-seconds 28800
```

`--prefix` es la carpeta de esa run dentro del TAR. Usa `.` si los archivos
están en la raíz. El comando contrasta las respuestas cronometradas, la
transcripción y los tiempos de herramientas con los SHA-256 de
`integrity.json`. Conserva los archivos existentes y enumera las trazas que
siguen faltando. Para las primeras runs que terminaron sin sello se admite
`--transfer-receipt` si el recibo del operador verifica tanto el archivo
completo como el manifiesto, los eventos y el estado de esa run.

Las proporciones de tiempo usan la unión de los intervalos y particionan el
tiempo observado. Dentro de una ejecución, el validador tiene prioridad sobre
el comando que lo invoca. Los solapamientos de ejecución con razonamiento y con
el resto de la petición ocupan columnas propias. El tiempo sin evidencia queda
sin atribuir. Un cero medido significa que no se observó esa combinación.
La cobertura cuenta las runs con algún intervalo medible de cada tipo.
La leyenda muestra esta cobertura por agente para la selección visible.
En las categorías de solapamiento, el numerador cuenta las runs con ambas
mediciones disponibles, incluso cuando coincidieron durante cero segundos.

Las gráficas de evolución usan diez partes iguales del **presupuesto original**.
Cada episodio completo se asigna por su inicio. Para cada envío se suma el
razonamiento observado entre la recepción anterior y la actual, y se asigna a
la décima de recepción. Solo se incluyen ventanas con razonamiento observado.
La opción **Intervalo total** mide el tiempo activo entre dos admisiones del
controlador. Para el primer envío cuenta desde el inicio de la run. Incluye
ejecución, validación y espera además de razonamiento. Las pausas entre
continuaciones quedan fuera y dos admisiones simultáneas dan un intervalo de
cero. Esta métrica se exporta como `submission_interval` en `activity.csv`.

En las gráficas de duración, cada punto representa la mediana de las medianas
de las runs con datos. Si las medianas positivas abarcan un factor de cien o
más, el eje usa escala logarítmica. Si también hay ceros medidos se usa
`log(1 + t/c)`, donde `c` es la potencia de diez inmediatamente inferior o
igual a la menor duración positiva en segundos. La leyenda de cada gráfica
muestra la cobertura por modelo y permite destacar su curva. Al señalar un
tramo o enfocarlo con el teclado se ven los valores de todos los modelos. Una
serie interrumpida carece de puntos posteriores y los huecos permanecen
visibles. `activity.csv` contiene los tamaños de muestra y las medianas por
run. `runs.csv` incluye los segundos de cada categoría y el recuento del
validador.

## Índice GTOC-Bench

Para cada edición y presupuesto de tiempo y tokens, cada run aporta su mejor
puntuación válida. El porcentaje de un par es cien veces la media de sus runs
dividida por la puntuación **oficial publicada del equipo ganador** de esa
edición. El índice es la media aritmética de esos porcentajes, con el mismo peso
por edición. Puede superar el 100 %. La referencia histórica es fija aunque
se incorporen agentes. El índice requiere datos del par y una referencia positiva
en todas las ediciones incluidas. El gráfico general muestra **Under evaluation**
hasta que el par alcanza cinco runs independientes por edición. El desglose
muestra las medias disponibles desde la primera run y marca con un asterisco
las que tienen menos de cinco. La tabla desplegable incluye cada tamaño
de muestra y el **índice entre agentes**, que emplea como referencia la mejor
media de los pares principales de cada edición con el mismo presupuesto.

El numerador utiliza las reglas del benchmark y el denominador conserva las
reglas históricas. Para una misma solución presentada ocho horas después de
abrirse el plazo de envíos, la fórmula temporal de GTOC 11 da un 78,35 % adicional
y la de GTOC 13 da el bono máximo, un 13 %. En GTOC X, el incremento sería del
94,08 %. El benchmark fija esos factores a uno. En GTOC 12, el coeficiente de
cada asteroide empezaba en uno y disminuía con la masa ya registrada en la
clasificación. El bench mantiene ese valor inicial. La solución ganadora de JPL
obtuvo 22.532,672 puntos oficiales y devolvió 25.192,7 kg. El índice usa los
puntos oficiales. [Reglas de GTOC 11](../problems/gtoc11/statement.md#merit-function-used-by-this-benchmark) ·
[Reglas de GTOC 13](../problems/gtoc13/statement.md#32-time-bonus-c) ·
[Reglas de GTOC X](../problems/gtocx/statement.md) ·
[Reglas de GTOC 12](https://gtoc12.tsinghua.edu.cn/competition/theProblem) ·
[Resultados de JPL publicados por ESA](https://sophia.estec.esa.int/gtoc_portal/?page_id=1261)

`comparison.json` exporta ambos cálculos bajo `indices`. `reference_kind`
identifica la referencia histórica. `references`, `parts` y `score` contienen
los denominadores oficiales, los porcentajes por edición y su media.
`agent_references`, `agent_parts` y `agent_score` recogen el cálculo relativo a
los agentes. `sample_sizes`, `target_runs` y `provisional` documentan la cobertura.

La presentación toma como referencia el índice compuesto y los resultados por
ejercicio, la paleta y los iconos de proveedores de [Artificial Analysis](https://artificialanalysis.ai/agents/coding-agents).

## Recuperación del consumo nativo

Codex nativo registra una observación por respuesta del turno actual en el
historial del CLI, incluidas las compactaciones. El identificador de respuesta
evita repetir consumo al releer el archivo. En segmentos antiguos el comparador
reconoce una compactación únicamente si los registros ordinarios del turno
coinciden en orden y en las cuatro categorías con el contador original. Suma
las respuestas recuperadas desde su fecha de finalización en el reloj activo,
valora cada respuesta según su contexto y propaga el incremento a las
continuaciones. Los resúmenes y las evidencias selladas conservan su contenido.
Cada segmento exporta `recovered_compactions` y `recovered_tokens`.
