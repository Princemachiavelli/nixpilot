# Springbok, the chestnut driving model of openpilot 1.0: the tree has it only compiled for chestnut (AMD GPU on
# USB, big_driving_tinygrad.pkl); its ONNX is on Hugging Face. The checkpoint of that pkl
# (f22e06e5-.../56320/96459b27-.../32768), the inputs of the 1.0 driving model: sim-test-springbok-upstream.
{ fetchurl }:
{
  name = "springbok";
  onnx = fetchurl {
    name = "springbok_driving_supercombo.onnx";
    url = "https://huggingface.co/commaai/openpilot_driving_models/resolve/main/96459b27-133d-440c-9c50-3eb0f95bcb58/32768/big_driving_supercombo.onnx";
    sha256 = "833d8f965c5db6dcfdf4ef6a5ac29e1470283b3e10bb6c0fd9094c3cca5b6432";
  };
}
