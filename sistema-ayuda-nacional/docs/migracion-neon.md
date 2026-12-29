# Base de datos en Neon, respaldo y restauración

Guía vigente al **2026-12-29**.

## Por qué

La base gratuita de Render (`ayuda-terremoto-db`) venció el **22/11/2026** y el
sistema quedó caído. La base de producción pasa a **Neon Postgres** (plan
Free), que es Postgres real y no tiene vencimiento por tiempo como la base
gratuita de Render.

Mientras la base no está lista (o mientras el servicio de Render despierta),
la API responde **503 JSON con `Retry-After`**. La PWA guarda los reportes y
solicitudes en IndexedDB y los reintenta con espera creciente, y la sesión no
se cierra por un 503.

## Cómo conectar Neon

La cadena de conexión es un secreto. **No la pegues en un chat, issue, PR ni
commit**: va directamente al panel de Render y a los secretos de GitHub.

### 1. Crear el proyecto en Neon

1. Entra a [neon.tech](https://neon.tech) y crea un proyecto (por ejemplo
   `ayuda-terremoto`) en una región cercana.
2. En el panel del proyecto, copia la **connection string** que empieza por
   `postgresql://`. Neon puede mostrar una cadena con `-pooler` en el host
   (conexión pooled) o la directa; para el respaldo y la restauración siempre
   se usa la directa (ver abajo).

### 2. Configurar Render

En el servicio `ayuda-terremoto-nacional` de Render:

1. Entra a **Environment** y edita la variable `DATABASE_URL`.
2. Pega ahí la connection string de Neon y guarda los cambios.
3. Revisa que el despliegue arranque y que la API cree las tablas y siembre
   los 33 departamentos al iniciar. El blueprint ya declara `DATABASE_URL`
   con `sync: false` (secreto manual), no como base gestionada por Render.
4. Confirma el estado con los dos endpoints de salud:
   - `GET /vivo`: responde 200 sin tocar la base (solo proceso vivo).
   - `GET /salud`: consulta la base; responde 200 si todo está bien y 503 con
     el detalle si la base no contesta.

### 3. Configurar los secretos y variables de GitHub

En **Settings → Secrets and variables → Actions** del repositorio:

- **Secret `DATABASE_URL`**: la misma connection string de Neon. La usa el
  workflow de respaldo `.github/workflows/respaldo.yml`. Es un secreto: no se
  imprime ni se sube al artefacto.
- **Variable `RESPALDO_CLAVE_PUBLICA`**: la clave pública de `age` (empieza
  por `age1...`) con la que se cifra cada respaldo. Sin esta variable el
  workflow falla y no sube nada.
- **Variable opcional `PG_CLIENT_VERSION`**: versión mayor del cliente de
  Postgres para el respaldo; por defecto `17` (se instala desde el
  repositorio oficial PGDG). Debe ser igual o superior a la versión mayor
  del servidor. Para Neon hoy alcanza con 17.
- **Variable opcional `API_URL`**: URL del despliegue para el monitoreo; por
  defecto `https://ayuda-terremoto-nacional.onrender.com`.

Para generar un par de llaves de `age` en tu máquina:

```bash
age-keygen -o respaldo-age.txt
# Guarda el archivo privado fuera del repositorio.
# Copia la línea "public key: age1..." a la variable RESPALDO_CLAVE_PUBLICA.
```

La clave privada no se guarda en GitHub: solo se usa al restaurar, en tu
máquina o en un entorno seguro.

## Respaldo diario y manual

`.github/workflows/respaldo.yml` corre todos los días a las 04:00 UTC y
también se puede lanzar a mano desde **Actions → Respaldo de la base de datos
→ Run workflow**.

Qué hace y qué garantiza:

- Instala `postgresql-client-${PG_CLIENT_VERSION}` desde el repositorio
  oficial PGDG y `age`.
- Toma `pg_dump --format=custom` usando el secreto `DATABASE_URL`. Si la
  dirección trae `-pooler`, lo quita para usar la conexión directa, como
  recomienda Neon para volcados.
- Verifica que el volcado no esté vacío y que `pg_restore --list` lo pueda
  leer antes de cifrarlo.
- Cifra el volcado con `age` hacia `RESPALDO_CLAVE_PUBLICA` y borra el
  volcado en claro.
- Sube **solo el archivo cifrado** como artefacto de GitHub Actions, con
  retención de **30 días**.
- Si falta la clave pública, falta `DATABASE_URL`, el volcado queda vacío o
  no se puede leer, el flujo falla y no sube nada.
- El repositorio es público: el workflow nunca imprime la cadena de conexión
  ni el contenido de la base, y se niega a subir un respaldo sin cifrar.

## Cómo restaurar

Necesitas `age`, `psql` y `pg_restore` (cliente de la misma versión mayor o
superior que el servidor). Descarga el artefacto cifrado desde la ejecución
del workflow en GitHub Actions y ejecuta:

```bash
RESPALDO_CLAVE_PRIVADA="AGE-SECRET-KEY-1..." \
  scripts/restaurar.sh respaldo-20261229T040000Z.dump.age \
  "postgresql://usuario:clave@host.neon.tech/neondb?sslmode=require"
```

También puedes pasar la identidad con un archivo:

```bash
scripts/restaurar.sh respaldo.dump.age "postgresql://..." \
  --identidad /ruta/al/respaldo-age.txt
```

Comportamiento de `scripts/restaurar.sh`:

- Descifra con `age` y verifica el resultado con `pg_restore --list` antes de
  tocar la base destino.
- Quita `-pooler` de la dirección destino, si aparece, para usar la conexión
  directa de Neon.
- **Se niega a restaurar si la base destino ya tiene datos** (alguna tabla con
  filas), salvo que se pase `--forzar`.
- Restaura con `pg_restore --clean --if-exists --single-transaction`, sin
  dueños ni privilegios. Si falla, la transacción no deja cambios a medias.
- Nunca imprime la cadena de conexión.

Con `--forzar` se reemplazan los objetos existentes en la base destino: úsalo
solo si es intencional y después de confirmar que el respaldo es el correcto.

## Límites del plan Free de Neon

Verificado en [neon.com/docs/introduction/plans](https://neon.com/docs/introduction/plans)
el **2026-12-29** (la página indica última actualización 2026-12-23):

| Límite | Plan Free |
|---|---|
| Costo | $0/mes |
| Proyectos | 100 |
| Ramas por proyecto | 10 |
| Cómputo | 100 CU-hours por proyecto y mes |
| Autoscaling | Hasta 2 CU (≈8 GB de RAM) |
| Scale to zero | A los 5 minutos de inactividad (no se puede desactivar) |
| Almacenamiento Postgres | 1 GB por proyecto, hasta 20 GB en total por cuenta |
| Transferencia de red pública | 5 GB por proyecto y mes |
| Restore instantáneo (historial) | Hasta 6 horas, máximo 1 GB de cambios por proyecto |
| Snapshots manuales | 1 |
| Retención de métricas | 1 día |

Los límites se aplican por proyecto. Según la documentación de Neon, al
agotar la cuota de cómputo o de red el proyecto se suspende hasta el mes
siguiente o hasta subir de plan, y al llenarse el almacenamiento fallan las
escrituras; no se borran los datos por esos límites. Para este sistema (texto
y coordenadas, sin archivos ni imágenes) 1 GB de almacenamiento sobra de
lejos.

## Límites y advertencias del respaldo

- Los artefactos de GitHub Actions se conservan **30 días**. No reemplazan un
  respaldo externo de largo plazo; si hace falta guardar más tiempo, descarga
  y archiva los `.dump.age` en un lugar seguro.
- El restore instantáneo de Neon en Free solo cubre 6 horas hacia atrás.
- Un respaldo descargado sigue cifrado con tu clave pública de `age`; sin la
  clave privada correspondiente no se puede restaurar.
- El workflow no imprime errores crudos de `pg_dump` para no filtrar el host
  de la base en los logs públicos.
