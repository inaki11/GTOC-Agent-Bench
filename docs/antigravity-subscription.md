# Antigravity con suscripción de Google

El perfil [Neon XHigh](../configs/antigravity-neon-subscription.yaml) usa
el CLI oficial `agy` fijado en `environments/agents.lock.json` e instalado
en el host. La sesión de Google se
autentica mediante el flujo oficial por SSH. Las credenciales quedan en el
cliente del host. El proceso de optimización y el validador conservan el
contenedor y los límites del benchmark. La opción de créditos adicionales
del CLI se desactiva para estas evaluaciones.

El CLI parte de un directorio dedicado del controlador. Sus permisos y el
hook `PreToolUse` restringen las acciones al ejecutor MCP `gtoc/exec` y a
la finalización del turno. El ejecutor entra al contenedor con UID 1000 y
registra comandos, salidas, códigos de retorno y tiempos. Los accesos
denegados quedan registrados en `native-client/tool-policy.jsonl`. El
controlador detiene la prueba si observa una herramienta ajena completada.
La preparación comprueba el catálogo de la cuenta y la versión del binario.
El proceso del benchmark establece `AGY_CLI_DISABLE_AUTO_UPDATE=true` para
mantener la versión fijada durante la ejecución. Los dos primeros intentos
de la cola pendiente del 1 de diciembre se detuvieron en preflight cuando el
cliente se actualizó de 1.5.20 a 1.5.21. Ambos terminaron con cero tokens.

## Continuar una prueba de Parley

```sh
gtoc resume /ruta/al/run-sellado \
  --native-antigravity-auth \
  --config configs/antigravity-neon-subscription.yaml \
  --results /ruta/a/los-resultados --detach
```

La migración conserva el presupuesto restante, los archivos verificados,
la puntuación acumulada y la transcripción del último tramo. Los registros
sellados siguen enlazados en la cadena de continuaciones. El CLI abre una
conversación nueva y recibe instrucciones para consultar el historial como
datos. El manifiesto registra el cambio de cliente, transporte y reloj. El
CLI controla su propio límite por respuesta y sus reintentos. El
controlador sigue imponiendo el presupuesto total mediante el reloj de pared.

## Continuar en el mismo nodo

`gtoc resume` recupera el workspace sellado y la conversación oficial por su
identificador de auditoría. El nodo debe conservar esa conversación en la
sesión local del CLI. La continuación usa un contenedor nuevo y conserva el
presupuesto restante. Con `--memory-gb` puede registrarse un cambio de límite
de RAM y `--workspace-gb` permite cambiar el espacio de trabajo.

Con `agy` 1.5.21, usa `--workspace-only` en campañas auditadas. Se observó que
una conversación retomada ejecutó un hook que seguía apuntando al registro
sellado del tramo anterior. Este modo abre una conversación nueva con los
archivos y la transcripción del tramo previo, y mantiene su presupuesto
restante y su enlace de auditoría.

Las ejecuciones oficiales pueden compartir la sesión de Antigravity con
conversaciones separadas. Para compartir un nodo, el benchmark sigue exigiendo
una configuración explícita de CPU, RAM e identificadores de las otras pruebas
activas. La suscripción puede aplicar una cuota de inferencia conjunta.

## Métricas y auditoría

- `agent/transcript.jsonl` conserva la salida NDJSON oficial con las horas
  de recepción. Cada paso completado se contabiliza una vez. El contador final
  permite conciliar diferencias y deja los tokens residuales sin atribución
  temporal precisa.
- El CLI informa la entrada sin caché y las lecturas de caché por separado.
  Se suman para obtener la entrada total. El razonamiento es un subconjunto
  de la salida.
- Los cortes conservan las respuestas ya registradas y anotan consumo
  desconocido cuando el cliente no confirma el resultado final.
- Se conservan las evaluaciones, las capturas del workspace, los recursos y
  los informes de progreso habituales. Esta modalidad registra la actividad
  que expone el CLI y carece de capturas del tráfico HTTP de inferencia.
  Los precios públicos en los informes son equivalentes API.

[Autenticación oficial por SSH](https://antigravity.google/docs/install/#remote-ssh-oauth-flow)
· [Salida estructurada del CLI](https://antigravity.google/docs/cli/headless/)
