# Admisión de inferencias del agente Antigravity

## Causa y alcance

El SDK oficial puede solapar su llamada principal con inferencias auxiliares,
como la clasificación de programas que esperan entrada por teclado. El bloqueo
anterior serializaba las llamadas sin garantizar FIFO. Además, aplicaba
`recovery.max_retry_wait_seconds` a la espera local y, al superarla, detenía la
ejecución completa con `infrastructure_failure`, incluso con una inferencia sana
en curso. Era un fallo del benchmark; por sí solo no demuestra cuota agotada ni
fallo del modelo o del proveedor.

La política nueva se selecciona por `agent.id: antigravity`, con cualquier
proveedor. Codex usando el catálogo de Antigravity conserva su política anterior.
La autenticación, la fijación del modelo y del razonamiento, los protocolos y la
contabilidad de consumo siguen pasando por la misma pasarela.

## Cola y plazos

```yaml
agent:
  id: antigravity
admission:
  max_pending_requests: 16
  wait_seconds: null
```

El controlador reserva un ticket al recibir cada petición de modelo, antes de
enviarla a un trabajador. Solo el primer ticket puede iniciar una inferencia.
Se conserva una única inferencia simultánea; se retira una petición cancelada y
el siguiente ticket mantiene su turno. La capacidad incluye una inferencia y
hasta 16 peticiones pendientes por defecto. El límite configurable de pendientes
es de 1 a 64. Una cola llena devuelve `429 / local_model_queue_full` y no crea
trabajo adicional en el ejecutor.

`admission.wait_seconds` es independiente de los reintentos del proveedor. Por
defecto es `null`: se espera turno hasta que se cancele la petición o se agote el
presupuesto de la prueba. Un valor positivo limita la espera en segundos activos
del experimento. Superarlo devuelve `503 / local_model_queue_timeout` solo a esa
petición; no llama a `budget.stop`, no congela el contenedor ni inicia una
recuperación del proveedor. El propio SDK puede decidir terminar tras recibir un
error local; la pasarela no garantiza que un cliente tolere una cola llena.

Esperar turno consume tiempo de prueba. Una pausa de recuperación del proveedor
confirmada por el controlador sigue excluyéndose del reloj activo. Los plazos
de conexión, silencio y duración máxima de un intento pertenecen a
`provider.timeouts`; los reintentos y las pausas pertenecen a `recovery`. Los
límites globales de tiempo y tokens siguen deteniendo todas las inferencias.

## Control, cancelación y registro

Las peticiones al modelo tienen un ejecutor acotado independiente. Los cuatro
trabajadores de control quedan disponibles para estado, validación y demás
rutas autorizadas. Las validaciones siguen serializadas por su propia guarda.

El puente detecta una desconexión TCP también mientras aún no se han enviado
cabeceras. El controlador retira el ticket pendiente o cancela la tarea HTTP
activa correspondiente. Cancelar un auxiliar no cierra la conexión principal ni
el servicio compartido de CLIProxyAPI. Se conserva la traza y el consumo parcial
conocido; no se inventan tokens de una respuesta incompleta ni se afirma que el
proveedor haya dejado de facturar solo porque se cerró el transporte local.

`model-admission.json` conserva la política efectiva, también para configuraciones
antiguas sin la nueva sección. `events.jsonl` registra recepción, secuencia,
posición inicial, admisión, tiempos de espera activo y real, rechazos y cierre
por `client_request_id`. Los rechazos anteriores al proveedor también quedan
registrados. Los intentos admitidos conservan sus identificadores de petición,
metadatos, consumo y evidencias de cierre del transporte habituales.

## Verificación

Las regresiones de admisión fuerzan que los trabajadores arranquen en orden
inverso, saturan la cola, cancelan tickets, rechazan tramas inválidas y comprueban
que estado y evaluación responden mientras las inferencias esperan. Las pruebas
con sockets reales comprueban desconexión antes de cabeceras, cancelación por
petición, conservación de consumo parcial y una inferencia posterior, con y sin
respuesta almacenada para recuperación. La integración del SDK oficial utiliza
un proveedor HTTP sintético y carga auxiliar generada por una herramienta de
prueba para forzar el solapamiento con la siguiente llamada real del SDK. Así la
regresión no depende de heurísticas ni temporizadores internos del SDK para
producir una cola concreta. No utiliza credenciales ni inferencias externas.

Verificación local del 12 de noviembre de 2026: 841 pruebas unitarias aprobadas
y una omisión opcional; 16 integraciones aprobadas. Incluyen el SDK 0.1.23,
cancelación con sockets reales, validación durante la espera, restauración de
conversación, recuperación ante sobrecarga y silencio, Codex, OpenHands,
SWE-agent, mini-SWE-agent y Claude Code oficial en el host. Se comprueban los
protocolos Responses, Chat Completions y Anthropic; el cliente Claude emulado
dentro del contenedor no se incluyó en esa regresión. Las evidencias locales
quedan en `results/antigravity-fifo-20261112/verification.json` y sus informes
JUnit asociados.

El cambio necesita actualizar el controlador y la imagen de una nueva ejecución
o continuación. Los procesos ya iniciados conservan su código congelado.
