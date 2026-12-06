{ config, lib, pkgs, ... }:
let
  cfg = config.services.wechat-service;
in {
  options.services.wechat-service = {
    enable = lib.mkEnableOption "headless WeChat iLink service";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.python313Packages.callPackage ./package.nix { };
    };
    listenAddress = lib.mkOption { type = lib.types.str; default = "127.0.0.1"; };
    port = lib.mkOption { type = lib.types.port; default = 8765; };
    configFile = lib.mkOption {
      type = lib.types.str;
      default = "/etc/wechat-service/config.toml";
      description = "Runtime TOML path. Keep secrets in credential files.";
    };
    credentialFiles = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Map of systemd credential names to runtime paths, such as sops-nix secret paths.";
    };
  };
  config = lib.mkIf cfg.enable {
    users.groups.wechat-service = { };
    users.users.wechat-service = {
      isSystemUser = true;
      group = "wechat-service";
    };
    environment.systemPackages = [ cfg.package ];
    systemd.services.wechat-service = {
      description = "WeChat iLink notifications and conversations";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      environment = {
        WECHAT_SERVICE_DATA_DIR = "/var/lib/wechat-service";
        WECHAT_SERVICE_LISTEN = cfg.listenAddress;
        WECHAT_SERVICE_PORT = toString cfg.port;
      };
      serviceConfig = {
        User = "wechat-service";
        Group = "wechat-service";
        LoadCredential = lib.mapAttrsToList (name: source: "${name}:${source}") cfg.credentialFiles;
        ExecStart = "${lib.getExe' cfg.package "wechat-service"} --config ${lib.escapeShellArg cfg.configFile} serve";
        StateDirectory = "wechat-service";
        StateDirectoryMode = "0700";
        RuntimeDirectory = "wechat-service";
        RuntimeDirectoryMode = "0700";
        UMask = "0077";
        Restart = "on-failure";
        RestartSec = "5s";
        TimeoutStopSec = "20s";
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" "AF_INET6" ];
        StandardOutput = "journal";
        StandardError = "journal";
      };
    };
  };
}
