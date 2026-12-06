{
  description = "Headless WeChat iLink notifications and conversations";

  inputs.nixpkgs.url = "github:nixos/nixpkgs/dd3cfcafd3168dacca0c76edcb40f60247041ade";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      eachSystem = nixpkgs.lib.genAttrs systems;
    in {
      packages = eachSystem (system:
        let pkgs = nixpkgs.legacyPackages.${system}; in {
          default = pkgs.python313Packages.callPackage ./nix/package.nix { };
          wechat-service = self.packages.${system}.default;
        });
      checks = eachSystem (system: {
        package = self.packages.${system}.default;
        module = (nixpkgs.lib.nixosSystem {
          inherit system;
          modules = [
            self.nixosModules.default
            {
              system.stateVersion = "26.05";
              services.wechat-service.enable = true;
              services.wechat-service.configFile = "/etc/wechat-service/config.toml";
            }
          ];
        }).config.system.build.units."wechat-service.service".unit;
      });
      devShells = eachSystem (system:
        let pkgs = nixpkgs.legacyPackages.${system}; in {
          default = pkgs.mkShell { packages = [ pkgs.python313 pkgs.uv pkgs.ruff ]; };
        });
      nixosModules.default = import ./nix/module.nix;
    };
}
