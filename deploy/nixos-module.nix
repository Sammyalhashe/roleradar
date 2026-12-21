self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.roleradar;
  stateDirectoryName = lib.removePrefix "/var/lib/" cfg.dataDir;
  schedulerApiHost = if builtins.elem cfg.host [ "0.0.0.0" "::" ] then "127.0.0.1" else cfg.host;

  commonService = {
    User = "roleradar";
    DynamicUser = true;
    Restart = "on-failure";
    RestartSec = 5;
    NoNewPrivileges = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    PrivateTmp = true;
    ProtectKernelTunables = true;
    ProtectKernelModules = true;
    ProtectControlGroups = true;
    RestrictSUIDSGID = true;
    LockPersonality = true;
    EnvironmentFile = lib.mkIf (cfg.environmentFile != null) cfg.environmentFile;
  };
in
{
  options.services.roleradar = {
    enable = lib.mkEnableOption "RoleRadar job radar";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "roleradar.packages.\${system}.default";
      description = "RoleRadar package providing the roleradar and roleradar-scheduler binaries.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8420;
      description = "TCP port the API listens on.";
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "Address the API binds to.";
    };

    dataDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/roleradar";
      description = "State directory (database and resumes). Must live under /var/lib.";
    };

    openFirewall = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Open the API port in the firewall.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = "/run/secrets/roleradar.env";
      description = "Environment file, typically providing ROLERADAR_SECRET_KEY from sops.";
    };

    fcmCredentialsFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = "/run/secrets/roleradar_fcm";
      description = "Firebase service-account JSON used to send native Android push notifications; null disables FCM.";
    };

    cliProviders = lib.mkOption {
      type = lib.types.listOf (lib.types.enum [ "claude" "codex" ]);
      default = [ ];
      description = "AI CLI providers to enable (ROLERADAR_CLI_PROVIDERS).";
    };

    cliSandbox = lib.mkOption {
      type = lib.types.bool;
      default = cfg.cliProviders != [ ];
      defaultText = lib.literalExpression "config.services.roleradar.cliProviders != [ ]";
      description = "Run the provider CLIs inside bubblewrap (ROLERADAR_CLI_SANDBOX=bwrap); lets non-admin users sign in with their own subscription.";
    };

    extraPath = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      example = lib.literalExpression "[ pkgs.claude-code pkgs.codex ]";
      description = "Packages added to the service PATH so the provider CLIs can be found.";
    };

    syncIntervalMinutes = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 0;
      description = "Initial automatic sync interval in minutes; 0 disables it.";
    };

    allowedHosts = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "*" ];
      example = [ "roleradar.example.com" "localhost" "127.0.0.1" ];
      description = "Host headers the API accepts (ROLERADAR_ALLOWED_HOSTS); restrict it to defeat DNS rebinding.";
    };

    scheduler.enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Run the roleradar-scheduler service that triggers periodic syncs.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [{
      assertion = lib.hasPrefix "/var/lib/" cfg.dataDir;
      message = "services.roleradar.dataDir must be under /var/lib (it is managed via StateDirectory).";
    }];

    networking.firewall.allowedTCPPorts = lib.mkIf cfg.openFirewall [ cfg.port ];

    systemd.services.roleradar = {
      description = "RoleRadar API";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      path = cfg.extraPath ++ lib.optional cfg.cliSandbox pkgs.bubblewrap;
      environment = {
        HOST = cfg.host;
        PORT = toString cfg.port;
        HOME = cfg.dataDir;
        ROLERADAR_DATA_DIR = cfg.dataDir;
        ROLERADAR_CLI_PROVIDERS = lib.concatStringsSep "," cfg.cliProviders;
        ROLERADAR_CLI_SANDBOX = if cfg.cliSandbox then "bwrap" else "none";
        ROLERADAR_SYNC_INTERVAL_MINUTES = toString cfg.syncIntervalMinutes;
        ROLERADAR_ALLOWED_HOSTS = lib.concatStringsSep "," cfg.allowedHosts;
      } // lib.optionalAttrs (cfg.fcmCredentialsFile != null) {
        ROLERADAR_FCM_CREDENTIALS_FILE = "%d/fcm";
      };
      serviceConfig = commonService // lib.optionalAttrs (cfg.fcmCredentialsFile != null) {
        LoadCredential = "fcm:${cfg.fcmCredentialsFile}";
      } // lib.optionalAttrs cfg.cliSandbox {
        # bwrap needs a fresh /proc mount, which ProtectKernelTunables' locked /proc submounts forbid.
        # Never bind the host /proc into the sandbox instead: it exposes this service's environ and files.
        ProtectKernelTunables = false;
      } // {
        TasksMax = 512;
        ExecStart = "${cfg.package}/bin/roleradar";
        StateDirectory = stateDirectoryName;
        StateDirectoryMode = "0700";
        ReadWritePaths = [ cfg.dataDir ];
      };
    };

    systemd.services.roleradar-scheduler = lib.mkIf cfg.scheduler.enable {
      description = "RoleRadar sync scheduler";
      wantedBy = [ "multi-user.target" ];
      after = [ "roleradar.service" ];
      wants = [ "roleradar.service" ];
      environment.ROLERADAR_API_BASE_FOR_SCHEDULER = "http://${schedulerApiHost}:${toString cfg.port}";
      serviceConfig = commonService // {
        ExecStart = "${cfg.package}/bin/roleradar-scheduler";
      };
    };
  };
}
