"""Génère les stubs gRPC dans grpc_service/ (Windows, Linux, Docker).

Usage, depuis la racine du projet :  python scripts/gen_proto.py
Les stubs ne sont PAS commités : ils dépendent de la version de grpcio-tools.
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

subprocess.run(
    [sys.executable, "-m", "grpc_tools.protoc", "-I", "protos",
     "--python_out=grpc_service", "--grpc_python_out=grpc_service", "protos/tunihara.proto"],
    cwd=ROOT, check=True,
)
# protoc écrit « import tunihara_pb2 » : on le rend relatif au paquet grpc_service.
grpc_file = ROOT / "grpc_service" / "tunihara_pb2_grpc.py"
text = grpc_file.read_text(encoding="utf-8")
text = text.replace("\nimport tunihara_pb2 as tunihara__pb2", "\nfrom . import tunihara_pb2 as tunihara__pb2")
grpc_file.write_text(text, encoding="utf-8")
print("Stubs générés dans grpc_service/")
