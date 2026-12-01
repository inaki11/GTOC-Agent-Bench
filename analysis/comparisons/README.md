# Informes comparativos

Este directorio recibe los informes generados a partir de los experimentos del
operador. Los resultados privados y los informes derivados no se versionan en
Git. Una copia nueva del repositorio incluye el generador, la plantilla de
precios y la configuración de presentación; el informe se produce cuando hay
runs disponibles.

```sh
uv run gtoc compare --results results \
  --wall-seconds 28800 --output analysis/comparisons/current
```

El informe local se abre en `current/index.html`. Cada pestaña de problema
incluye el resumen, la clasificación histórica, el progreso y la actividad.
En Progreso se puede elegir el eje, comparar las medias en el Pareto y
desplegar las runs individuales. La página también incluye el índice general,
la metodología y el selector de modelos. La pestaña de GTOC X figura en construcción.

Qué harness forman la comparación principal, qué modelos se omiten y el orden
del selector se fijan en [`analysis/report.yaml`](../report.yaml). La generación
es local, sin credenciales ni llamadas a modelos. Cada cadena de continuaciones
cuenta como una evaluación; con n=1 por par, la dispersión no es estimable. La
[documentación](../../docs/comparative-analysis.md) explica las medias,
continuaciones, plantilla de precios y puestos históricos.
