# Dear ImGui with ImPlot and the GLFW/OpenGL 3 backends, as commaai/dependencies (imgui/build.sh) builds them for
# cabana and jotpluggler: the commits of build.sh, one static libimgui.a, the headers in include/, a static
# libglfw3.a. Newer than nixpkgs (1.91.4): the tools use the 1.92 API. GLFW is the nixpkgs package built static
# (its dlopen paths stay absolute); the wheel's lib/mesa (copies of the host's libGL) is libglvnd.
{
  lib,
  stdenv,
  fetchFromGitHub,
  glfw,
  libGL,
}:
let
  glfwStatic = glfw.overrideAttrs (_o: {
    cmakeFlags = [ (lib.cmakeBool "BUILD_SHARED_LIBS" false) ];
  });
  # comma's commit: the implot of nixpkgs is built for the imgui of nixpkgs (1.91)
  implot = fetchFromGitHub {
    owner = "epezent";
    repo = "implot";
    rev = "93c801b4bb801c5c11031d880b6af1d1f70bd79d";
    hash = "sha256-Tk0sn80F89Cw7qT+cdKEjfCPiYQcEO85jqEkxsOhyK4=";
  };
in
stdenv.mkDerivation {
  pname = "imgui-comma";
  version = "1.92.7";
  strictDeps = true;
  src = fetchFromGitHub {
    owner = "ocornut";
    repo = "imgui";
    rev = "934c6a5f5ef2355d6df25395d555cb71f790c4e9";
    hash = "sha256-7lxmvUQvEDjYlSRsTxk99QTscO4EhS3aDGoIRrFeHyI=";
  };
  buildInputs = [
    glfwStatic
    libGL
  ];
  buildPhase = ''
    runHook preBuild
    mkdir -p obj
    for s in imgui.cpp imgui_draw.cpp imgui_tables.cpp imgui_widgets.cpp imgui_demo.cpp \
        backends/imgui_impl_opengl3.cpp backends/imgui_impl_glfw.cpp ${implot}/implot.cpp ${implot}/implot_items.cpp; do
      $CXX -c -O2 -fPIC -I. -Ibackends -I${implot} $s -o obj/$(basename ''${s%.cpp}).o
    done
    $AR rcs libimgui.a obj/*.o
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    mkdir -p $out/include $out/lib
    cp imgui.h imgui_internal.h imconfig.h imstb_rectpack.h imstb_textedit.h imstb_truetype.h \
      backends/imgui_impl_opengl3.h backends/imgui_impl_opengl3_loader.h backends/imgui_impl_glfw.h \
      ${implot}/implot.h ${implot}/implot_internal.h $out/include/
    cp -r ${lib.getDev glfwStatic}/include/GLFW $out/include/
    cp libimgui.a ${glfwStatic}/lib/libglfw3.a $out/lib/
    ln -s ${lib.getLib libGL}/lib $out/lib/mesa
    runHook postInstall
  '';
  meta = {
    description = "Dear ImGui, ImPlot and GLFW as comma builds them for cabana and jotpluggler";
    homepage = "https://github.com/ocornut/imgui";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
  };
}
