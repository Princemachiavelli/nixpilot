# Method (2) installable openpilot branch: takes a nix-branch and updates its agnos.json and
# AGNOS_VERSION to point at a NixOS image manifest, so openpilot's updater flashes NixOS to the
# inactive A/B slot (docs/architecture.md, (2) method a).
{
  runCommand,
  name,
  branch,
  manifest,
}:
runCommand "openpilot-os-branch-${name}"
  {
    passthru = {
      inherit manifest;
      inherit (branch) runtime cache;
    };
  }
  ''
    cp -r ${branch} $out
    chmod -R u+w $out
    # system/hardware/comma/agnos.json is a link to it
    cp ${manifest}/agnos.json $out/openpilot/common/hardware/comma/agnos.json
    version=$(< ${manifest}/VERSION)
    esc_version=$(printf '%s' "$version" | sed 's/[\\&|]/\\&/g')
    sed -i "s|export AGNOS_VERSION=\"[^\"]*\"|export AGNOS_VERSION=\"$esc_version\"|" $out/launch_env.sh
    grep -qF "export AGNOS_VERSION=\"$version\"" $out/launch_env.sh
  ''
