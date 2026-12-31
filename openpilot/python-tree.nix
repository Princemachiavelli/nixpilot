# Python environments that contain an openpilot tree, in place of PYTHONPATH.
#
# The tree keeps its layout: openpilot finds the panda firmware, its programs and its assets from the real path of
# common/basedir.py. A .pth file in site-packages adds the tree and its sub-repos to sys.path, thus each process of
# the environment has them: also with `python -I`, below sudo and with an empty environment. PYTHONPATH still comes
# first, for tests that replace a sub-repo.
{ lib }:
let
  # the submodule paths of SConstruct (submodule_python_paths)
  subRepos = [
    "jetlink"
    "msgq"
    "opendbc"
    "rednose"
    "teleoprtc"
    "tinygrad"
  ];
in
rec {
  # `python`: an environment of python.withPackages. Python reads the .pth files in the order of their names.
  withPaths =
    {
      python,
      name ? "openpilot",
      paths,
      packages ? [ ],
    }:
    python.override (o: {
      extraLibs =
        o.extraLibs
        ++ packages
        ++ [
          (python.pkgs.toPythonModule (
            python.pkgs.pkgs.writeTextDir "${python.sitePackages}/${name}.pth" (
              lib.concatMapStrings (p: "${p}\n") paths
            )
          ))
        ];
    });

  # The tree, with the sub-repos that are Python packages (python-packages.nix) from their packages.
  withTree =
    {
      python,
      tree,
      treePackages ? tree.pythonPackages or [ ],
      packages ? [ ],
    }:
    withPaths {
      inherit python;
      packages = packages ++ treePackages;
      paths = [
        "${tree}"
      ]
      ++ map (r: "${tree}/${r}_repo") (lib.subtractLists (map (p: p.pname) treePackages) subRepos);
    };
}
