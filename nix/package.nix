{ buildPythonApplication, fastapi, filelock, hatchling, httpx, platformdirs, pydantic
, pytestCheckHook, qrcode, uvicorn }:

buildPythonApplication {
  pname = "wechat-service";
  version = "0.1.0";
  pyproject = true;
  src = builtins.path {
    name = "wechat-service-src";
    path = ../.;
    filter = path: type:
      builtins.elem (baseNameOf path) [
        "src" "tests" "pyproject.toml" "wechat_service"
      ] || (type == "regular" && builtins.match "[a-z_][a-z_0-9]*\\.py" (baseNameOf path) != null);
  };
  build-system = [ hatchling ];
  dependencies = [ fastapi filelock httpx platformdirs pydantic qrcode uvicorn ];
  nativeCheckInputs = [ pytestCheckHook ];
  pythonImportsCheck = [ "wechat_service.cli" ];
}
