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
    export PATH="/run/wrappers/bin:$PATH:/run/current-system/sw/bin"
    ${builtins.readFile ./nixpilot-powersave.sh}
  '';
}
