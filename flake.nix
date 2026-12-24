{
  description = "Casting filter: matching casting calls from Telegram chats, delivered by a bot";

  inputs.nixpkgs.url = "github:nixos/nixpkgs/nixos-26.11";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAll = f: nixpkgs.lib.genAttrs systems (s: f nixpkgs.legacyPackages.${s});
    in
    {
      packages = forAll (pkgs: {
        default = pkgs.callPackage ./package.nix { };
      });

      # Builds the package with the host's nixpkgs.
      nixosModules.default = ./module.nix;

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [
              ps.telethon
              ps.openai
              ps.anthropic
              ps.aiohttp
            ]))
          ];
        };
      });
    };
}
