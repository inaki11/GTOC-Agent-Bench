# Inicio de sesión de Codex con una cuenta de ChatGPT

## Cómo se conectó la cuenta en Spark2

El 17 de noviembre de 2026 se autorizó una sesión independiente para el
benchmark mediante el cliente oficial de Codex. Se instaló en Spark2 la versión
fijada **Codex CLI 0.164.0**, sin sustituir la instalación personal, y se creó
un perfil privado para el benchmark. El usuario completó en el
navegador el inicio de sesión y el consentimiento solicitados por Codex.

El cliente oficial guarda y renueva su propia sesión en el servidor. No se
extrajo la sesión de la aplicación de Codex del ordenador ni se copiaron sus
credenciales. Los perfiles se guardan en `~/.config/gtoc-bench/codex/<perfil>`.
Su contenido es privado y se guarda fuera del repositorio y de los resultados.

Antes se intentó el acceso delegado de GTOC-Bench a la misma cuenta, pero la
política de acceso de la cuenta lo rechazó con
`3p_delegated_access_policy_denied`. La autorización nativa posterior utiliza
el flujo del cliente oficial y es una sesión distinta.

## Preparación de otro servidor o perfil

En el servidor donde se ejecutará la evaluación, desde `bench/`:

```sh
uv run gtoc install-agent codex
uv run gtoc auth login codex --profile servidor
uv run gtoc auth status codex --profile servidor
```

El comando de login delega en el cliente oficial. Completa el flujo que este
indique en el navegador. Para un servidor sin navegador, el cliente también
admite `uv run gtoc auth login codex --profile servidor --device-auth` cuando
la cuenta permite ese método. Autoriza un perfil separado en cada máquina,
en lugar de copiar sesiones entre servidores.

Para seleccionar la sesión en una configuración del benchmark:

```yaml
agent:
  id: codex
  version: 0.164.0
provider:
  id: openai
  protocol: responses
  auth_method: codex_subscription
  profile: servidor
```

El ejemplo completo está en `configs/codex-native.yaml`. Para salir del perfil:
`uv run gtoc auth logout codex --profile servidor`.

## Funcionamiento y comprobaciones

El cliente autenticado se ejecuta en el host y utiliza su `exec-server` dentro
del contenedor como usuario 1000. El entorno local del cliente se desactiva
con `include_local = false`, por lo que las herramientas del agente deben
ejecutarse en el contenedor. El perfil de autenticación no se monta en él.

La comprobación realizada en Spark2 reconoció una sesión de ChatGPT y el
modelo `gpt-6.1-sol` con razonamiento `max`. También confirmó que el entorno
seleccionado era el contenedor y que un intento de usar el entorno local fue
rechazado. Fue una comprobación de metadatos: **no incluyó inferencia**. Por
tanto, confirma el inicio de sesión y la selección de modelo, pero no demuestra
por sí sola que una petición real o una continuación vayan a funcionar.

La recuperación paginada se verificó después con dos reanudaciones consecutivas,
sin inferencia. El JSONL se importa con un nombre canónico dentro de `sessions`,
con un único archivo activo por sesión y un índice nuevo por tramo. Las copias
anteriores se conservan fuera de la búsqueda de sesiones. Esto evita tanto
`no rollout found` como la selección de una ruta antigua al reconstruir el índice.

La cuenta también respondió a peticiones reales de Sol y recuperó el identificador
de la conversación y la puntuación previa. El primer tramo se detuvo mediante el
controlador al detectar que el instalador había omitido el auxiliar oficial
`codex-code-mode-host`. Su tiempo y tokens consumidos permanecen registrados
para auditoría. Según la decisión del usuario del 18 de noviembre, ese tramo
y los tramos cuyo CLI era inaccesible se descartan de los resultados. La
repetición recupera el presupuesto del último checkpoint utilizable, sin
heredar trabajo ni conversación de los tramos descartados. El instalador ahora
conserva los ejecutables del directorio oficial de la plataforma y verifica el
auxiliar antes de iniciar una evaluación, además de comprobar el paquete con
su SHA-512 fijado. Los detalles de preparación y los recibos están en
`results/sol12-sonnet13-resume-20261117/`.

## Comprobación del CLI dentro del contenedor

La continuación de Sol agotó el presupuesto, pero no pudo registrar nuevas
validaciones: el `COPY` de una imagen derivada conservó permisos `0600` en
archivos del CLI, legibles para el supervisor y no para el UID 1000 del agente.
Los 16.930,2 kg registrados son la puntuación heredada. El tramo debe tratarse
como afectado por infraestructura, sin concluir que el optimizador no mejoró.
La Astra posterior utiliza una imagen afectada por el mismo error.

El finalizador de imágenes ahora normaliza el código del benchmark como
root y legible (`0755` en directorios, `0644` en archivos), manteniendo los
permisos protegidos del validador. El adaptador nativo también proporciona
explícitamente el endpoint del benchmark, el proxy de paquetes y las cachés.
Antes de iniciar presupuesto o inferencia, ejecuta el CLI real como UID 1000
y comprueba una consulta de estado al controlador. La imagen reparada se
probó sin red externa, sin credenciales y sin inferencia; los 65 módulos son
legibles y la consulta de estado funciona. La decisión y las huellas de los
tramos descartados están en `results/disqualified-runs.json`; los diagnósticos
y los reemplazos, en `results/astra-cli-repair-20261118/`. Astra se repite desde
cero con 8 h, porque su CLI fallaba desde el arranque. Sol se recupera del
checkpoint anterior a la imagen defectuosa. La reparación no se aplica
silenciosamente a una prueba viva.

## Catálogo del cliente nativo (20 de noviembre de 2026)

En `codex_subscription`, el cliente autenticado del host verifica el modelo
exacto y su nivel de razonamiento mediante `model/list`. El contenedor aporta
`exec-server`; su catálogo sin autenticar no se utiliza para validar modelos.
La doble comprobación anterior podía rechazar Terra antes de empezar, pese a
estar anunciado en el cliente autenticado. La comprobación de versión del
ejecutor y los controles del CLI y del juez siguen siendo obligatorios.

La admisión nativa se prueba para Terra, Sol y Astra hasta el punto inmediatamente
anterior a iniciar el reloj, prohibiendo `turn/start`. Esto permite detectar
errores del arranque real sin consumir tokens ni presupuesto de evaluación.
