{ lib, python3Packages }:

python3Packages.buildPythonApplication {
  pname = "casting-filter";
  version = "0.1.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./casting_filter
    ];
  };

  build-system = [ python3Packages.setuptools ];

  dependencies = with python3Packages; [
    telethon
    openai
    anthropic
    aiohttp
  ];

  pythonImportsCheck = [ "casting_filter.app" ];

  meta = {
    description = "Forwards matching casting calls from Telegram chats via a bot";
    mainProgram = "casting-filter";
  };
}
