{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.casting-filter;

  # https://core.telegram.org/resources/cidr.txt (MTProto, used by both the
  # user session and the bot).
  telegramIPs = [
    "91.105.192.0/23"
    "91.108.4.0/22"
    "91.108.8.0/22"
    "91.108.12.0/22"
    "91.108.16.0/22"
    "91.108.20.0/22"
    "91.108.56.0/22"
    "149.154.160.0/20"
    "185.76.151.0/24"
    "2001:67c:4e8::/48"
    "2001:b28:f23c::/48"
    "2001:b28:f23d::/48"
    "2001:b28:f23f::/48"
    "2a0a:f280::/32"
  ];

  # https://www.cloudflare.com/ips/ : api.haimaker.ai and openrouter.ai (decision
  # models) are behind Cloudflare.
  # An IP filter can't tell one Cloudflare site from another (that's SNI);
  # what it does guarantee is no LAN, tailnet or local services.
  cloudflareIPs = [
    "103.21.244.0/22"
    "103.22.200.0/22"
    "103.31.4.0/22"
    "104.16.0.0/13"
    "104.24.0.0/14"
    "108.162.192.0/18"
    "131.0.72.0/22"
    "141.101.64.0/18"
    "162.158.0.0/15"
    "172.64.0.0/13"
    "173.245.48.0/20"
    "188.114.96.0/20"
    "190.93.240.0/20"
    "197.234.240.0/22"
    "198.41.128.0/17"
    "2400:cb00::/32"
    "2405:8100::/32"
    "2405:b500::/32"
    "2606:4700::/32"
    "2803:f800::/32"
    "2a06:98c0::/29"
    "2c0f:f248::/32"
  ];

  # https://platform.claude.com/docs/en/api/ip-addresses (inbound):
  # api.anthropic.com, for Claude models.
  anthropicIPs = [
    "160.79.104.0/23"
    "153.61.224.0/22"
    "2607:6bc0::/48"
  ];
in
{
  options.services.casting-filter = {
    enable = lib.mkEnableOption "the casting filter bot";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { }";
    };

    environmentFile = lib.mkOption {
      type = lib.types.path;
      description = ''
        File with the secrets, one VAR=value per line: TG_API_ID, TG_API_HASH
        (my.telegram.org), BOT_TOKEN (@BotFather), LLM_API_KEY (the gateway's),
        ANTHROPIC_API_KEY (for a "claude-..." model) and/or DECISION_API_KEY
        (OpenRouter's, for a decision model), and OWNER_ID:
        the actor's numeric Telegram id (@userinfobot shows it). Optionally
        ADMIN_IDS: ids of others who may change the list of chats. Not
        secrets, but they identify people, so they stay out of the Nix
        config.
      '';
    };

    webappUrl = lib.mkOption {
      type = with lib.types; nullOr str;
      default = null;
      example = "https://casting.example.org";
      description = ''
        Public address of the Mini App for the profile (worker/ in the
        source). The bot then answers its requests on the unix socket
        /run/casting-filter/web.sock: point the tunnel's ingress for that
        hostname at it. null: no Mini App.
      '';
    };

    settings = lib.mkOption {
      type = with lib.types; attrsOf str;
      default = { };
      example = {
        LLM_REASONING_EFFORT = "high";
      };
      description = ''
        Other environment variables, see casting_filter/config.py:
        LLM_BASE_URL, LLM_MODEL, LLM_REASONING_EFFORT, LLM_SHADOW_MODELS,
        LLM_FALLBACK_MODEL, DECISION_BASE_URL, GATE, LOG_LEVEL.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    # `doas casting-filter-login`: log in the account the bot reads channels
    # with (phone, code, cloud password), into the service's own state. The
    # service is stopped meanwhile: both would use the same session file.
    environment.systemPackages = [
      (pkgs.writeShellScriptBin "casting-filter-login" ''
        set -eu
        ${config.systemd.package}/bin/systemctl stop casting-filter
        trap '${config.systemd.package}/bin/systemctl start casting-filter' EXIT
        ${config.systemd.package}/bin/systemd-run --pty --wait --collect --quiet \
          --unit=casting-filter-login \
          -p DynamicUser=yes -p StateDirectory=casting-filter -p StateDirectoryMode=0700 \
          -p UMask=0077 -p EnvironmentFile=${cfg.environmentFile} \
          ${lib.getExe cfg.package} login
      '')
    ];

    systemd.services.casting-filter = {
      description = "Casting filter bot";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      # Never give up restarting: no network after a reboot, Telegram down
      # for an hour — it just comes back.
      startLimitIntervalSec = 0;
      environment = cfg.settings // {
        PYTHONUNBUFFERED = "1";
      }
      // lib.optionalAttrs (cfg.webappUrl != null) {
        WEBAPP_URL = cfg.webappUrl;
        WEBAPP_SOCKET = "/run/casting-filter/web.sock";
      };

      serviceConfig = {
        ExecStart = lib.getExe cfg.package;
        EnvironmentFile = cfg.environmentFile;
        Restart = "always";
        RestartSec = 30;

        # Holds the Telegram session of someone else's account: nobody but
        # this unit reads it. DynamicUser also implies ProtectSystem=strict,
        # PrivateTmp, NoNewPrivileges, RestrictSUIDSGID and RemoveIPC.
        DynamicUser = true;
        StateDirectory = "casting-filter";
        StateDirectoryMode = "0700";
        # The Mini App's socket: the tunnel's user must get to it.
        RuntimeDirectory = lib.mkIf (cfg.webappUrl != null) "casting-filter";
        RuntimeDirectoryMode = "0755";
        WorkingDirectory = "%S/casting-filter";
        UMask = "0077";

        # Telegram and the LLM APIs, nothing else: not this host, the LAN or
        # the tailnet. DNS goes through nscd's unix socket (not filtered), or
        # resolved's stub where there is no nscd.
        IPAddressDeny = "any";
        IPAddressAllow = telegramIPs ++ cloudflareIPs ++ anthropicIPs ++ [ "127.0.0.53" ];
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];

        CapabilityBoundingSet = "";
        ProtectHome = true;
        PrivateDevices = true;
        PrivateUsers = true;
        ProtectHostname = true;
        ProtectClock = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        RestrictNamespaces = true;
        RestrictRealtime = true;
        LockPersonality = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [
          "@system-service"
          "~@privileged"
          "~@resources"
        ];

        # A filtered syscall fails with EPERM instead of killing the bot.
        SystemCallErrorNumber = "EPERM";

        MemoryMax = "512M";
        CPUWeight = 50;
      };
    };
  };
}
