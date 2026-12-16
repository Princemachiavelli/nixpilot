# The openpilot repo and its submodules.
#   repo:      GitHub owner/name of the upstream repo
#   path:      submodule path in openpilot (null for openpilot itself)
#   submodule: submodule name in openpilot's .gitmodules
{
  openpilot = {
    repo = "commaai/openpilot";
    path = null;
    submodule = null;
  };
  opendbc = {
    repo = "commaai/opendbc";
    path = "opendbc_repo";
    submodule = "opendbc";
  };
  panda = {
    repo = "commaai/panda";
    path = "panda";
    submodule = "panda";
  };
  msgq = {
    repo = "commaai/msgq";
    path = "msgq_repo";
    submodule = "msgq";
  };
  rednose = {
    repo = "commaai/rednose";
    path = "rednose_repo";
    submodule = "rednose_repo";
  };
  teleoprtc = {
    repo = "commaai/teleoprtc";
    path = "teleoprtc_repo";
    submodule = "teleoprtc_repo";
  };
  tinygrad = {
    repo = "tinygrad/tinygrad";
    path = "tinygrad_repo";
    submodule = "tinygrad";
  };
}
