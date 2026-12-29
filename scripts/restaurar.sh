#!/usr/bin/env bash
# Descifra un respaldo .dump.age y lo restaura en la base Postgres indicada.
#
# Uso:
#   scripts/restaurar.sh <respaldo.dump.age> <url_destino> [--forzar] [--identidad ARCHIVO]
#
# La clave privada de age se toma de --identidad, de la variable
# RESPALDO_CLAVE_PRIVADA (contenido de la llave) o de ~/.config/age/keys.txt.
# Se niega a restaurar si la base destino ya tiene datos, salvo --forzar.
# Necesita: age, psql y pg_restore (cliente de la misma versión mayor o
# superior que el servidor; ver docs/migracion-neon.md).

set -euo pipefail

mostrar_uso() {
  cat <<'USO'
Uso: scripts/restaurar.sh <respaldo.dump.age> <url_destino> [--forzar] [--identidad ARCHIVO]

  <respaldo.dump.age>  Archivo cifrado descargado del artefacto de GitHub Actions.
  <url_destino>        Cadena de conexión de la base donde se va a restaurar.
  --forzar             Permite restaurar aunque la base destino ya tenga datos.
  --identidad ARCHIVO  Archivo con la clave privada de age (o usar RESPALDO_CLAVE_PRIVADA).

Ejemplo:
  RESPALDO_CLAVE_PRIVADA="AGE-SECRET-KEY-..." \
    scripts/restaurar.sh respaldo-20261229.dump.age "postgresql://.../neondb?sslmode=require"
USO
}

ARCHIVO=""
DESTINO=""
FORZAR=0
IDENTIDAD=""

while [ $# -gt 0 ]; do
  case "$1" in
    --forzar)
      FORZAR=1
      shift
      ;;
    --identidad)
      if [ $# -lt 2 ]; then
        echo "Falta el archivo después de --identidad." >&2
        exit 1
      fi
      IDENTIDAD="$2"
      shift 2
      ;;
    -h|--help)
      mostrar_uso
      exit 0
      ;;
    -*)
      echo "Opción desconocida: $1" >&2
      mostrar_uso >&2
      exit 1
      ;;
    *)
      if [ -z "$ARCHIVO" ]; then
        ARCHIVO="$1"
      elif [ -z "$DESTINO" ]; then
        DESTINO="$1"
      else
        echo "Argumento de más: $1" >&2
        mostrar_uso >&2
        exit 1
      fi
      shift
      ;;
  esac
done

if [ -z "$ARCHIVO" ] || [ -z "$DESTINO" ]; then
  mostrar_uso >&2
  exit 1
fi

if [ ! -f "$ARCHIVO" ]; then
  echo "No existe el archivo de respaldo: $ARCHIVO" >&2
  exit 1
fi

for herramienta in age psql pg_restore; do
  if ! command -v "$herramienta" >/dev/null 2>&1; then
    echo "Falta la herramienta '$herramienta' en el PATH." >&2
    exit 1
  fi
done

TMP=$(mktemp -d)
limpiar() {
  rm -rf "$TMP"
}
trap limpiar EXIT INT TERM

IDENTIDAD_EFECTIVA=""
if [ -n "$IDENTIDAD" ]; then
  if [ ! -f "$IDENTIDAD" ]; then
    echo "No existe el archivo de identidad: $IDENTIDAD" >&2
    exit 1
  fi
  IDENTIDAD_EFECTIVA="$IDENTIDAD"
elif [ -n "${RESPALDO_CLAVE_PRIVADA:-}" ]; then
  IDENTIDAD_EFECTIVA="$TMP/identidad.txt"
  umask 077
  printf '%s\n' "$RESPALDO_CLAVE_PRIVADA" > "$IDENTIDAD_EFECTIVA"
  chmod 600 "$IDENTIDAD_EFECTIVA"
else
  IDENTIDAD_POR_DEFECTO="${XDG_CONFIG_HOME:-$HOME/.config}/age/keys.txt"
  if [ -f "$IDENTIDAD_POR_DEFECTO" ]; then
    IDENTIDAD_EFECTIVA="$IDENTIDAD_POR_DEFECTO"
  else
    echo "No hay clave privada de age: usa --identidad o exporta RESPALDO_CLAVE_PRIVADA." >&2
    exit 1
  fi
fi

descifrado="$TMP/respaldo.dump"
if ! age --decrypt --identity "$IDENTIDAD_EFECTIVA" --output "$descifrado" "$ARCHIVO" 2>"$TMP/age.err"; then
  echo "No se pudo descifrar el respaldo (¿clave privada incorrecta o archivo dañado?)." >&2
  exit 1
fi

if [ ! -s "$descifrado" ]; then
  echo "El respaldo descifrado está vacío; no se toca la base destino." >&2
  exit 1
fi

if ! pg_restore --list "$descifrado" >/dev/null 2>&1; then
  echo "El respaldo descifrado no se puede leer con pg_restore; no se toca la base destino." >&2
  exit 1
fi

# Para Neon, pg_restore también va por la conexión directa (sin "-pooler").
url_destino="${DESTINO//-pooler/}"

if ! psql "$url_destino" -v ON_ERROR_STOP=1 -Atq -c "SELECT 1" >/dev/null 2>&1; then
  echo "No se pudo conectar a la base destino." >&2
  exit 1
fi

if [ "$FORZAR" -ne 1 ]; then
  tablas=$(psql "$url_destino" -v ON_ERROR_STOP=1 -At -c \
    "SELECT format('%I.%I', table_schema, table_name)
       FROM information_schema.tables
      WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
        AND table_type = 'BASE TABLE'")
  hay_datos=0
  if [ -n "$tablas" ]; then
    while IFS= read -r tabla; do
      [ -n "$tabla" ] || continue
      fila=$(psql "$url_destino" -v ON_ERROR_STOP=1 -At -c "SELECT 1 FROM ${tabla} LIMIT 1")
      if [ -n "$fila" ]; then
        hay_datos=1
        break
      fi
    done <<< "$tablas"
  fi
  if [ "$hay_datos" -eq 1 ]; then
    echo "La base destino ya tiene datos. No se restaura encima; usa --forzar si es intencional." >&2
    exit 1
  fi
fi

if ! pg_restore --no-owner --no-privileges --clean --if-exists --single-transaction \
  --dbname="$url_destino" "$descifrado"; then
  echo "pg_restore falló; la transacción no dejó cambios a medias." >&2
  exit 1
fi

echo "Restauración completada en la base destino."
