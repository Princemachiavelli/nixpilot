{
  lib,
  fetchFromGitHub,
  python312Packages,
  writableTmpDirAsHomeHook,
}:

python312Packages.buildPythonApplication (finalAttrs: {
  pname = "subarulink";
  version = "0.7.21-unstable-2026-12-17";
  pyproject = true;

  src = fetchFromGitHub {
    owner = "G-Two";
    repo = "subarulink";
    rev = "3bc2d6769e72e9984a42f5fa356558505cf3b457";
    hash = "sha256-ahChLYC4CkG0LfA+DkLM7fdKbzlB229250HKNWX8nPw=";
  };

  build-system = with python312Packages; [ setuptools ];

  # PEP 758 (Python 3.14) unparenthesized except tuple -> Python 3.12 compatibility
  postPatch = ''
    substituteInPlace subarulink/app/cli.py \
      --replace-fail "except KeyboardInterrupt, EOFError:" "except (KeyboardInterrupt, EOFError):"
  '';

  dependencies = with python312Packages; [
    aiohttp
    stdiomask
  ];

  nativeCheckInputs =
    with python312Packages;
    [
      cryptography
      pytest-asyncio
      pytest-cov-stub
      pytestCheckHook
    ]
    ++ [
      writableTmpDirAsHomeHook
    ];

  # Python with the subarulink module, for os/modules/subaru-auto-lock.nix
  passthru.pythonEnv = python312Packages.python.withPackages (_: [
    (python312Packages.toPythonModule finalAttrs.finalPackage)
  ]);

  meta = {
    description = "CLI and Python package for interacting with MySubaru STARLINK-enabled vehicles";
    homepage = "https://github.com/G-Two/subarulink";
    license = lib.licenses.asl20;
    platforms = lib.platforms.linux ++ lib.platforms.darwin;
    mainProgram = "subarulink";
  };
})
