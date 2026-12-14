# A patchset selects a source and an ordered patch list for each component.
# To try a different fork, add a flake input and set `src` to it, or run
#   nix build .#panda-fw-ascent-2023 --override-input opendbc github:<owner>/opendbc/<rev>
{ inputs, lib }:
let
  # All *.patch files in dir, in file-name order (0001-, 0002-, ...)
  patchesIn = dir:
    map (n: dir + "/${n}")
      (lib.sort lib.lessThan
        (lib.filter (lib.hasSuffix ".patch")
          (lib.attrNames (builtins.readDir dir))));
in
{
  # Unmodified pins, the reference for each test
  upstream = {
    opendbc = { src = inputs.opendbc; patches = [ ]; };
    panda = { src = inputs.panda; patches = [ ]; };
  };

  # elkoled angle LKAS stack (commaai/opendbc #3945-#3949) + Ascent 2023 enable and FW versions
  ascent-2023 = {
    opendbc = { src = inputs.opendbc; patches = patchesIn ./ascent-2023/opendbc; };
    panda = { src = inputs.panda; patches = [ ]; };
  };
}
