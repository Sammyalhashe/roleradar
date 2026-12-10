{ pkgs, lib, config, ... }:

let
  linuxBrowsers = lib.optionalAttrs pkgs.stdenv.isLinux {
    PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers}";
    PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";
  };
in
{
  packages = [ pkgs.sqlite pkgs.jq pkgs.curl ];

  languages.python = {
    enable = true;
    package = pkgs.python312;
    uv.enable = true;
  };

  languages.javascript = {
    enable = true;
    package = pkgs.nodejs_22;
    npm.enable = true;
  };

  env = {
    ROLERADAR_DATA_DIR = "${config.devenv.root}/data";
    PORT = "8420";
    UV_PROJECT = "${config.devenv.root}/backend";
    UV_PYTHON_DOWNLOADS = "never";
    UV_PYTHON = "${pkgs.python312}/bin/python3";
  } // linuxBrowsers // lib.optionalAttrs pkgs.stdenv.isDarwin {
    PLAYWRIGHT_BROWSERS_PATH = "${config.devenv.state}/playwright";
  };

  enterShell = ''
    uv sync --quiet --project "$DEVENV_ROOT/backend"
    if [ -f "$DEVENV_ROOT/frontend/package.json" ] && [ ! -d "$DEVENV_ROOT/frontend/node_modules" ]; then
      (cd "$DEVENV_ROOT/frontend" && npm install --silent)
    fi
    ${lib.optionalString pkgs.stdenv.isDarwin ''
      [ -d "$PLAYWRIGHT_BROWSERS_PATH" ] || uv run --project "$DEVENV_ROOT/backend" playwright install chromium
    ''}
  '';

  processes = {
    api.exec = "cd \"$DEVENV_ROOT\" && uv run --project backend uvicorn roleradar.main:app --host 0.0.0.0 --port \"$PORT\" --reload --reload-dir backend/src";
    scheduler.exec = ''
      cd "$DEVENV_ROOT"
      export ROLERADAR_API_BASE_FOR_SCHEDULER="http://127.0.0.1:$PORT"
      exec uv run --project backend python -m roleradar.scheduler
    '';
    frontend.exec = ''
      cd "$DEVENV_ROOT/frontend"
      if [ ! -f package.json ]; then
        echo "frontend/package.json missing; nothing to serve" >&2
        exec sleep infinity
      fi
      [ -d node_modules ] || npm install
      exec npm run dev -- --host 0.0.0.0
    '';
  };

  scripts = {
    dev-test.exec = ''
      set -e
      cd "$DEVENV_ROOT"
      uv run --project backend pytest backend/tests "$@"
      if [ -f frontend/package.json ]; then
        (cd frontend && npx tsc --noEmit && npm test --silent)
      fi
    '';
    dev-e2e.exec = ''
      cd "$DEVENV_ROOT" && uv run --project backend pytest e2e "$@"
    '';
    dev-lint.exec = ''
      set -e
      cd "$DEVENV_ROOT"
      uv run --project backend ruff check --config backend/pyproject.toml backend e2e
      if [ -f frontend/package.json ]; then
        (cd frontend && npm run lint)
      fi
    '';
    dev-gen-types.exec = ''
      set -e
      cd "$DEVENV_ROOT"
      uv run --project backend python -m roleradar.export_openapi > frontend/openapi.json
      (cd frontend && npx openapi-typescript openapi.json -o src/api/schema.d.ts)
    '';
    build-prod.exec = ''
      set -e
      cd "$DEVENV_ROOT/frontend"
      npm ci
      npm run build
      echo "Run: uv run --project backend uvicorn roleradar.main:app --host 0.0.0.0 --port \''${PORT:-8420}"
    '';
  };
}
