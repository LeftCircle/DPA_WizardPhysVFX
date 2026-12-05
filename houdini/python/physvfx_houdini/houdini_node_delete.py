import os
import sys
import hou

source = os.path.abspath(sys.argv[1])
recovered = os.path.abspath(sys.argv[2])
node_path = "/stage/dodgeball_vel_field"

if source == recovered or os.path.exists(recovered):
    raise RuntimeError("Choose a new recovered filename.")

print("Setting manual update mode...", flush=True)
hou.setUpdateMode(hou.updateMode.Manual)

print(f"Loading {source}...", flush=True)
hou.hipFile.load(
    source,
    suppress_save_prompt=True,
    ignore_load_warnings=True,
)

print("Scene loaded. Looking for node...", flush=True)
node = hou.node(node_path)

if node is None:
    stage = hou.node("/stage")
    print("Nodes in /stage:", flush=True)
    if stage:
        for child in stage.children():
            print(" ", child.path(), flush=True)
    raise RuntimeError(f"Could not find {node_path}; check the node name above.")

print(f"Removing {node_path}...", flush=True)
node.destroy()

print(f"Saving {recovered}...", flush=True)
hou.hipFile.save(file_name=recovered)
print("Done.", flush=True)