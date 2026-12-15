{
  description = "RoleRadar: self-hosted job radar";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      mkPackages = pkgs:
        let
          python = pkgs.python312;
          pythonPackages = python.pkgs;

          frontend = pkgs.buildNpmPackage {
            pname = "roleradar-frontend";
            version = "0.1.0";
            src = lib.cleanSourceWith {
              src = ./frontend;
              filter = path: _type: !(builtins.elem (baseNameOf path) [ "node_modules" "dist" ]);
            };
            npmDepsHash = "sha256-kr7wyjwSBiXqYmkumy+VGOustV5F0ulMXm3J55pXktE=";
            installPhase = ''
              runHook preInstall
              cp -r dist $out
              runHook postInstall
            '';
          };

          backend = pythonPackages.buildPythonPackage {
            pname = "roleradar";
            version = "0.1.0";
            pyproject = true;
            src = lib.cleanSource ./backend;
            build-system = [ pythonPackages.hatchling ];
            dependencies = with pythonPackages; [
              fastapi
              uvicorn
              sqlalchemy
              aiosqlite
              httpx
              pydantic
              pydantic-settings
              python-multipart
              pypdf
              selectolax
              cryptography
              truststore
              playwright
              opentelemetry-api
              pywebpush
              mcp
              python-docx
              reportlab
              # fpdf2's test suite pulls in camelot-py and OpenCV, which are uncached and slow to build.
              (fpdf2.overridePythonAttrs { doCheck = false; })
            ] ++ pythonPackages.uvicorn.optional-dependencies.standard
              ++ pythonPackages.sqlalchemy.optional-dependencies.asyncio;
            pythonRelaxDeps = true;
            doCheck = false;
            pythonImportsCheck = [ "roleradar.main" "roleradar.scheduler" ];
          };

          pythonEnv = python.withPackages (_: [ backend ]);

          runtimeEnv = ''
            export ROLERADAR_FRONTEND_DIST="''${ROLERADAR_FRONTEND_DIST:-${frontend}}"
            ${lib.optionalString pkgs.stdenv.hostPlatform.isLinux ''
              export PLAYWRIGHT_BROWSERS_PATH="''${PLAYWRIGHT_BROWSERS_PATH:-${pkgs.playwright-driver.browsers}}"
              export PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=true
            ''}
          '';

          roleradar = pkgs.symlinkJoin {
            name = "roleradar-${backend.version}";
            paths = [
              (pkgs.writeShellScriptBin "roleradar" ''
                ${runtimeEnv}
                exec ${pythonEnv}/bin/python -m uvicorn roleradar.main:app \
                  --host "''${HOST:-0.0.0.0}" --port "''${PORT:-8420}" "$@"
              '')
              (pkgs.writeShellScriptBin "roleradar-scheduler" ''
                ${runtimeEnv}
                exec ${pythonEnv}/bin/python -m roleradar.scheduler "$@"
              '')
            ];
            passthru = { inherit backend frontend; };
            meta = {
              description = "Self-hosted job radar with per-resume AI ranking";
              mainProgram = "roleradar";
            };
          };
        in
        { inherit roleradar frontend; default = roleradar; };
    in
    {
      packages = forAllSystems mkPackages;

      nixosModules.default = import ./deploy/nixos-module.nix self;
    };
}
