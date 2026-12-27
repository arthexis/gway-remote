"""Reproducible native archive from reviewed package files only."""
from io import BytesIO
from pathlib import Path
import zipfile

PROFILE = "windows-user-v1"
MODULES = """
native_node native_receiver mcp_provider_delivery wireguard_satellite windows_stdio wireguard_enrollment_contract node_exec_contract
mcp_node_providers mcp_source_policy mcp_source_stdio mcp_source_registry
mcp_provider_deadlines mcp_tool_scope mcp_catalog mcp_provider_selection mcp_principal_admission
android_path_timing android_execution_contract
""".split()


def archive_bytes():
    source = Path(__file__).resolve().parent
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        def add(name, data):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, data)

        add("__main__.py", "from gway_remote.native_node import main\nmain()\n")
        add("gway_remote/__init__.py", "")
        for module in MODULES:
            add("gway_remote/" + module + ".py", (source / (module + ".py")).read_text(encoding="utf8"))
    return output.getvalue()
