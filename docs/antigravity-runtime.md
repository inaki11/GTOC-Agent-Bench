# Recuperación del runtime de Antigravity

La continuación `20261114T134129-3b010b299c13` alcanzó 4.864,2 kg, pero
después de `manage_task kill` sobre `task-712` su lector de pasos terminó sin
una respuesta final completa. Se enviaron dos mensajes de recuperación; el
primero devolvió un turno vacío y el siguiente quedó sin producir actividad
hasta el límite global, 4 h 51 min después. No fue el antiguo timeout de cola:
las 155 admisiones fueron FIFO y los transportes cancelados se cerraron por
petición.

El SDK 0.1.23 borra `main_trajectory_id` al empezar cada turno y lo restablece
al recibir pasos. Por ello `conversation_id = null` tras un turno vacío no
demuestra por sí solo que se haya borrado el checkpoint. Una prueba con el SDK
real y proveedor sintético reprodujo el cierre de WebSocket tras cancelar una
tarea, aunque una cancelación simple también puede terminar correctamente.
La causa interna del cierre nativo sigue sin estar establecida. Los bugs
confirmados del adaptador eran reutilizar una conexión terminada, reenviar
después de una recuperación sin pasos nuevos y esperar al SDK sin límite de
fase. Una prueba con cierre forzado del proceso nativo comprueba la restauración
del mismo checkpoint sin repetir el comando que ya había producido un efecto.

## Comportamiento

- Antes de recuperar un turno incompleto se deja publicar durante 0,5 s el
  trabajo nativo que ya puede estar arrancando y se drenan sus pasos públicos.
  Si ese trabajo completa la respuesta, no se añade ningún mensaje.
- Se conserva el identificador confirmado y se comprueba cuando el SDK vuelve
  a comunicar uno; no se cambia de conversación ni se repiten herramientas.
- Inicio, envío y primer paso nuevo tienen una guarda de 60 s sin progreso.
  Se usa el reloj activo de `/status`, excluyendo las pausas confirmadas del
  contenedor. Las inferencias en vuelo conservan sus propios plazos del host.
- Tras recibir trabajo nuevo del SDK no se aplica esa guarda a herramientas
  científicas largas. El límite global del experimento sigue siendo obligatorio.
- Una conexión cerrada o una fase sin progreso provoca un cierre acotado de la
  instancia anterior y su restauración desde el checkpoint oficial de la misma
  conversación. Un turno de recuperación vacío sigue esta misma vía en vez de
  reenviar ciegamente. Los mensajes y las reconexiones comparten un máximo de
  dos intentos, con el mismo texto neutral y sin repetir llamadas a herramientas.
  No se restaura la memoria de los procesos; el agente debe inspeccionar las
  tareas y los archivos persistidos.
- El cierre del SDK tiene una guarda de 10 s. Las fallas de fase salen con
  código 75: el controlador registra `agent_runtime_interrupted`, conserva el
  checkpoint, detiene el contenedor y guarda el presupuesto pendiente.

Los eventos `session.phase` registran fase, inicio, fin, intento, plazo y timeout.
Los eventos de turno incluyen el ID confirmado y el ID transitorio del SDK.
`session.recovery_requested` distingue las reconexiones con `mode: connection`;
`session.restored` registra el checkpoint restaurado y sus pasos disponibles.
La implementación se usa solo en el agente Antigravity; no cambia modelos,
proveedores, autenticación, cuotas o protocolos de los demás agentes.

## Consultas lentas al reloj local

En la continuación `20261130T152750-da938d6cb785` de Neon por Parley
en C2, Antigravity restauró su conversación y abrió una petición. Antes de
recibir cabeceras del proveedor, tres consultas consecutivas a `/status`
agotaron su límite individual de 1 s. El SDK interrumpió la fase
`first_step`, cerró la conexión y volvió a guardar el checkpoint. El
controlador registró `agent_runtime_interrupted`.

La guarda de estado ahora exige al menos tres errores consecutivos y 30 s
desde el primero. Una lectura correcta reinicia ambos contadores. Cada
`session.phase` con estado `clock_error` registra `consecutive_errors` y
`unavailable_seconds`. El presupuesto global, la guarda de fase y la
supervisión del controlador siguen aplicándose. Las pruebas cubren la
recuperación tras cuatro lecturas fallidas y el cierre si la indisponibilidad
persiste.

La continuación `20261130T153035-d6a56b949b98` restauró la misma
conversación y recibió HTTP 200 de Parley con la imagen corregida. Los 11,07 s
consumidos por el intento anterior se conservaron en la cuenta del presupuesto.

## Continuación de un presupuesto ya agotado

Un resultado sellado no se reescribe para descontar retrospectivamente un fallo.
Si el operador concede tiempo adicional, se declara explícitamente:

```sh
gtoc resume /ruta/al/checkpoint --additional-seconds SEGUNDOS \
  --recovery-reason 'Recuperación del tiempo perdido por un fallo documentado'
```

El nuevo tramo conserva conversación, archivos, puntuación y consumo anteriores.
`budget_extensions` registra el tiempo añadido y la causa. El reloj acumulado
original se conserva íntegro y el límite de tokens no se repone. Estas cadenas
se excluyen de las comparaciones automáticas del presupuesto original, pues ya
son continuaciones de investigación con tiempo adicional.
