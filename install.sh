#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DEST="${HOME}/.gemini/config/plugins/agy-cli-monitor"

ACTION="help"
DRY_RUN=0

for arg in "$@"; do
  case "$arg" in
    --install-plugin) ACTION="install" ;;
    --uninstall) ACTION="uninstall" ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help) ACTION="help" ;;
    *)
      echo "Uso: $0 [--install-plugin | --uninstall] [--dry-run]" >&2
      exit 1
      ;;
  esac
done

chmod +x \
  "${REPO_DIR}/bin/agy-monitor" \
  "${REPO_DIR}/bin/agy-monitor-toggle" \
  "${REPO_DIR}/bin/agy-statusline" \
  "${REPO_DIR}/bin/agy-hook" \
  "${REPO_DIR}/install.sh"

if [[ "$ACTION" == "install" ]]; then
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] mkdir -p \"$(dirname "$PLUGIN_DEST")\""
    echo "[dry-run] ln -sfn \"${REPO_DIR}\" \"${PLUGIN_DEST}\""
  else
    mkdir -p "$(dirname "$PLUGIN_DEST")"
    ln -sfn "${REPO_DIR}" "${PLUGIN_DEST}"
    echo "Plugin instalado em: ${PLUGIN_DEST} -> ${REPO_DIR}"
  fi
elif [[ "$ACTION" == "uninstall" ]]; then
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] rm -f \"${PLUGIN_DEST}\""
  elif [[ -L "$PLUGIN_DEST" ]]; then
    rm -f "$PLUGIN_DEST"
    echo "Symlink do plugin removido: ${PLUGIN_DEST}"
  else
    echo "Nenhum symlink encontrado em ${PLUGIN_DEST}."
  fi
fi

cat <<EOF

=== Próximos passos ===

1. Instale o plugin globalmente (se ainda não rodou com --install-plugin):
   ${REPO_DIR}/install.sh --install-plugin

2. Reinicie o agy e use o comando /monitor (não altera sua statusline):
   /monitor  |  /monitor open  |  /monitor close  |  /monitor width 50

3. Opcional — atalho zero-tokens no ~/.config/tmux/tmux.conf (Prefix + M):
   bind-key M run-shell "${REPO_DIR}/bin/agy-monitor-toggle"

4. Uso direto no terminal:
   ${REPO_DIR}/bin/agy-monitor
   ${REPO_DIR}/bin/agy-monitor --json
EOF
