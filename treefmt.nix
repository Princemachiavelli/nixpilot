# Formatters and linters for `nix fmt` (the flake's formatter) and `checks.treefmt`.
{ pkgs, ... }:
let
  toml = (pkgs.formats.toml { }).generate;

  rumdlConfig = toml "rumdl.toml" {
    global.disable = [
      "MD013" # line length: prose wraps near 100 columns, tables and URLs do not
      "MD014" # `$` before commands: console blocks mix commands and their output
      "MD076" # one spacing for every item of a list
    ];
  };

  typosConfig = toml "typos.toml" {
    # Git commit hashes and base64 SRI hashes: not words.
    default.extend-ignore-re = [
      "\\b[0-9a-f]{7,40}\\b"
      "sha256-[A-Za-z0-9+/]{40,}={0,2}"
    ];
    default.extend-identifiers = {
      # keep-sorted start
      EIN = "EIN"; # US tax number of a company (JLCPCB_ORDER.md)
      FoV = "FoV"; # Field of View
      USB_NOE = "USB_NOE"; # STM32 USB output enable signal (st_pins.json)
      propertys = "propertys"; # attribute in the KiCad file classes of atopile
      # keep-sorted end
    };
    default.extend-words = {
      # keep-sorted start
      ABL = "ABL"; # Qualcomm Android Boot Loader
      Inforce = "Inforce"; # Inforce 6701 SDM845 board vendor
      NED = "NED"; # North-East-Down navigation frame (orientationNED)
      Reserv = "Reserv"; # EFI memory map output (XBL.md)
      THT = "THT"; # Through-Hole Technology (PCB assembly)
      UDID = "UDID"; # Apple iOS Simulator / device identifier
      Wht = "Wht"; # White wire color abbreviation (Subaru harness)
      abl = "abl"; # Qualcomm abl partition / binary
      constan = "constan"; # constan.md
      controllen = "controllen"; # POSIX struct msghdr::msg_controllen
      hda = "hda"; # Intel HD Audio kernel module (snd_hda_intel)
      hsa = "hsa"; # tinygrad AMD HSA runtime (hsa.py)
      importd = "importd"; # systemd-importd service name
      metalness = "metalness"; # three.js material property (3D viewer of the cruise switch board)
      persisten = "persisten"; # upstream vamOS 0016 patch filename truncation
      som = "som"; # Jetson System-on-Module (hardware.nvidia-jetpack.som)
      thr = "thr"; # throttle CAN packet (cbmc_subaru_safety.c)
      tio = "tio"; # serial terminal CLI
      udid = "udid"; # Apple simctl JSON device identifier field
      # keep-sorted end
    };
  };
in
{
  projectRootFile = "flake.nix";

  programs = {
    # keep-sorted start block=yes
    deadnix.enable = true;
    keep-sorted.enable = true;
    nixfmt.enable = true;
    ruff-check.enable = true;
    ruff-format.enable = true;
    rumdl-check.enable = true;
    rumdl-format.enable = true;
    rustfmt = {
      enable = true; # style: rustfmt.toml
      edition = "2021";
    };
    shellcheck.enable = true;
    shfmt = {
      enable = true;
      indent_size = 2;
      simplify = true;
    };
    statix.enable = true;
    typos = {
      enable = true;
      configFile = toString typosConfig;
    };
    # keep-sorted end
  };

  settings = {
    formatter = {
      # Nix fixers rewrite code, so they run before nixfmt lays it out (lower runs first).
      deadnix.priority = 1;
      statix.priority = 2;
      nixfmt.priority = 3;
      # Ruff lint fixes before formatting.
      ruff-check.priority = 1;
      ruff-format.priority = 2;
      rumdl-check.options = [
        "--config"
        "${rumdlConfig}"
        "--no-cache"
      ];
      rumdl-format.options = [
        "--config"
        "${rumdlConfig}"
        "--no-cache"
      ];
    };
    global.excludes = [
      # Upstream patches, device trees, Renode board models, KiCad/Gerber CAD artifacts, and generated manifests/locks.
      "*.patch"
      "*.lock"
      "*.dtsi"
      "*.repl"
      "*.resc"
      "*.kicad_pcb"
      "*.kicad_pro"
      "*.kicad_sch"
      "*/manufacturing/*"
      "*/3d/cruise_interposer_3d.html"
      "openpilot/lfs.json"
    ];
  };
}
