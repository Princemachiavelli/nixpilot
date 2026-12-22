{
  writeShellApplication,
  coreutils,
  gnused,
  gawk,
}:
writeShellApplication {
  name = "nixpilot-powersave";
  runtimeInputs = [
    coreutils
    gnused
    gawk
  ];
  text = ''
    export PATH="/run/wrappers/bin:/run/current-system/sw/bin:$PATH"
    ${builtins.readFile ./nixpilot-powersave.sh}
  '';
}
