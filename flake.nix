{
  description = "Reproducible, debloated Windows 11 VM lab for Linux x86_64 (KVM) and macOS Apple Silicon (HVF)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  };

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-darwin" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAllSystems (pkgs:
        let
          isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
          runtimeDeps = [
            pkgs.qemu_kvm
            pkgs.swtpm
            pkgs.freerdp
            pkgs.libisoburn
            pkgs.openssh
            pkgs.curl
            pkgs.zstd
            pkgs.coreutils
          ] ++ pkgs.lib.optionals (!isDarwin) [
            pkgs.virt-viewer
            pkgs.glib
            pkgs.util-linux
            pkgs.xdg-utils
          ];
          winlab = pkgs.python3Packages.buildPythonApplication {
            pname = "winlab";
            version = "0.1.4";
            pyproject = true;
            src = ./.;
            build-system = [ pkgs.python3Packages.setuptools ];
            dependencies = [ pkgs.python3Packages.tkinter ];
            makeWrapperArgs = [
              "--prefix" "PATH" ":" (pkgs.lib.makeBinPath runtimeDeps)
            ];
            nativeCheckInputs = [ pkgs.python3 ];
            checkPhase = ''
              runHook preCheck
              python3 -m unittest discover -s tests -v
              runHook postCheck
            '';
            meta = with pkgs.lib; {
              description = "Reproducible, debloated Windows 11 VM lab for Linux KVM and macOS HVF";
              homepage = "https://github.com/keithxc/winlab";
              license = licenses.mit;
              mainProgram = "winlab";
              platforms = systems;
            };
          };
        in
        {
          default = winlab;
          inherit winlab;
        });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = "${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/winlab";
        };
      });

      checks = forAllSystems (pkgs: {
        unit-tests = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.python3
            pkgs.python3Packages.tkinter
            pkgs.qemu_kvm
            pkgs.swtpm
            pkgs.freerdp
            pkgs.libisoburn
            pkgs.zstd
          ] ++ pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [
            pkgs.virt-viewer
          ];
        };
      });
    };
}
