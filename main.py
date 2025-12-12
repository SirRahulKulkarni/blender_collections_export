"""
Export each child collection under the active scene into a separate .blend file,
with fully independent copies of objects, their geometry and materials/images.

Fix: bpy.data.libraries.write requires a set/iterable of ID datablocks (not a dict).
This script collects all duplicated ID datablocks into a set and passes that set to write().
"""

import bpy
import os
import re
from collections import deque
import datetime

# ---------- User options ----------
OUT_DIR = None                # None -> sibling folder next to the current .blend (or home if unsaved)
ADD_TIMESTAMP = False         # True to append timestamp to output folder
COMPRESS = True               # compress exported .blend files
USE_SCENE_CHILDREN_ONLY = True  # True: export only children of active scene.collection; False: export all bpy.data.collections
EXPORT_EMPTY_COLLECTIONS = False  # If True, export collections that contain no objects (writes empty scene)
# ---------- end options ----------

def sanitize_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip() or "collection"

def get_default_outdir():
    current_path = bpy.data.filepath
    if current_path:
        base_dir = os.path.dirname(current_path)
    else:
        base_dir = os.path.expanduser("~")
    folder = "collections_export"
    if ADD_TIMESTAMP:
        folder += "_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(base_dir, folder)

def collect_objects_recursive(collection, collected_set):
    """Collect objects from collection and its children recursively and instance_collections."""
    for ob in collection.objects:
        collected_set.add(ob)
        inst_col = getattr(ob, "instance_collection", None)
        if inst_col:
            for inst_ob in inst_col.objects:
                collected_set.add(inst_ob)
    for child in collection.children:
        collect_objects_recursive(child, collected_set)

def duplicate_image_safe(img):
    """Duplicate an Image datablock if possible. Returns the new image or original on failure."""
    try:
        new_img = img.copy()
        return new_img
    except Exception as e:
        print(f"    Warning: failed to copy Image '{getattr(img,'name',str(img))}': {e}")
        return img

def duplicate_material_and_images(mat, created_images_cache):
    """
    Duplicate a material and duplicate any image datablocks referenced by TEX_IMAGE nodes.
    Returns the new material.
    """
    try:
        new_mat = mat.copy()
    except Exception as e:
        print(f"    Warning: could not copy material '{mat.name}': {e}")
        return mat

    if getattr(new_mat, "use_nodes", False) and getattr(new_mat, "node_tree", None):
        for node in new_mat.node_tree.nodes:
            try:
                if getattr(node, "type", "") == "TEX_IMAGE":
                    img = getattr(node, "image", None)
                    if img:
                        if img in created_images_cache:
                            node.image = created_images_cache[img]
                        else:
                            new_img = duplicate_image_safe(img)
                            created_images_cache[img] = new_img
                            node.image = new_img
            except Exception as e:
                print(f"    Warning scanning node in material '{new_mat.name}': {e}")
    return new_mat

def duplicate_object_full(original_obj, created_mats_cache, created_images_cache):
    """
    Duplicate an object and its data; duplicate or reuse duplicated materials/images.
    Returns the new object (unlinked).
    """
    try:
        new_obj = original_obj.copy()
    except Exception as e:
        print(f"    Error: failed to copy object '{original_obj.name}': {e}")
        return None

    try:
        new_obj.animation_data_clear()
    except Exception:
        pass

    data = getattr(original_obj, "data", None)
    if data is not None:
        try:
            new_data = data.copy()
            new_obj.data = new_data
        except Exception as e:
            print(f"    Warning: failed to copy data for '{original_obj.name}': {e}")

    # duplicate material references
    try:
        # object material slots
        for i, slot in enumerate(getattr(new_obj, "material_slots", [])):
            mat = getattr(slot, "material", None)
            if mat:
                if mat in created_mats_cache:
                    new_mat = created_mats_cache[mat]
                else:
                    new_mat = duplicate_material_and_images(mat, created_images_cache)
                    created_mats_cache[mat] = new_mat
                try:
                    new_obj.material_slots[i].material = new_mat
                except Exception:
                    pass

        # data.materials (mesh materials)
        if getattr(new_obj, "data", None) and hasattr(new_obj.data, "materials"):
            for i, mat in enumerate(new_obj.data.materials):
                if mat:
                    if mat in created_mats_cache:
                        new_mat = created_mats_cache[mat]
                    else:
                        new_mat = duplicate_material_and_images(mat, created_images_cache)
                        created_mats_cache[mat] = new_mat
                    try:
                        new_obj.data.materials[i] = new_mat
                    except Exception:
                        pass
    except Exception as e:
        print(f"    Warning: material copy step failed for '{original_obj.name}': {e}")

    return new_obj

def write_collection_with_copies(target_collection, out_path, compress=True, allow_empty=False):
    """Duplicate objects + datablocks, put into temp collection & scene, write a .blend with a set of IDs."""
    print(f"\nExporting collection: '{target_collection.name}' -> {out_path}")

    collected_orig = set()
    collect_objects_recursive(target_collection, collected_orig)
    print(f"  Found {len(collected_orig)} object(s) (recursive).")

    if not collected_orig and not allow_empty:
        print("  Skipping (no objects).")
        return False

    created_mats_cache = {}
    created_images_cache = {}

    created_objects = []
    created_meshes = []
    created_curves = []
    created_armatures = []
    created_materials = []
    created_images = []
    created_cameras = []
    created_lights = []
    created_fonts = []

    tmp_col_name = f"EXPORT_TMP_COL_{sanitize_filename(target_collection.name)}"
    tmp_col = bpy.data.collections.new(tmp_col_name)

    # Duplicate objects
    for orig in collected_orig:
        new_obj = duplicate_object_full(orig, created_mats_cache, created_images_cache)
        if new_obj is None:
            print(f"    Warning: skipping object '{orig.name}' because duplication failed.")
            continue

        # register object by linking briefly to the current scene, then unlink (ensures object exists in bpy.data.objects)
        try:
            bpy.context.scene.collection.objects.link(new_obj)
            bpy.context.scene.collection.objects.unlink(new_obj)
        except Exception:
            # some Blender versions automatically register the object on copy
            pass

        created_objects.append(new_obj)
        d = getattr(new_obj, "data", None)
        if d is not None:
            t = d.bl_rna.name
            if t == "Mesh":
                created_meshes.append(d)
            elif t == "Curve":
                created_curves.append(d)
            elif t == "Armature":
                created_armatures.append(d)
            elif t == "Camera":
                created_cameras.append(d)
            elif t == "Light":
                created_lights.append(d)
            elif t == "Font":
                created_fonts.append(d)

    # collect created materials and images from caches
    created_materials = list(created_mats_cache.values())
    created_images = list(created_images_cache.values())

    # Link duplicated objects into tmp_col
    for new_obj in created_objects:
        try:
            tmp_col.objects.link(new_obj)
        except Exception as e:
            print(f"    Warning: failed to link duplicated object '{new_obj.name}' into temp collection: {e}")

    # create temporary scene and link tmp_col
    tmp_scene_name = f"EXPORT_TMP_SCENE_{sanitize_filename(target_collection.name)}"
    tmp_scene = bpy.data.scenes.new(tmp_scene_name)
    try:
        tmp_scene.collection.children.link(tmp_col)
    except Exception as e:
        print(f"    Error: failed to link temp collection into temp scene: {e}")
        _cleanup_temp_objects(tmp_col, created_objects, created_meshes, created_materials, created_images)
        try:
            bpy.data.collections.remove(tmp_col, do_unlink=True)
        except Exception:
            pass
        try:
            bpy.data.scenes.remove(tmp_scene, do_unlink=True)
        except Exception:
            pass
        return False

    # Build a set of ID datablocks to write
    ids_to_write = set()
    # objects
    for o in created_objects:
        ids_to_write.add(o)
    # data types
    for m in created_meshes: ids_to_write.add(m)
    for c in created_curves: ids_to_write.add(c)
    for a in created_armatures: ids_to_write.add(a)
    for cam in created_cameras: ids_to_write.add(cam)
    for l in created_lights: ids_to_write.add(l)
    for f in created_fonts: ids_to_write.add(f)
    # materials & images
    for mat in created_materials: ids_to_write.add(mat)
    for img in created_images: ids_to_write.add(img)
    # collections & scene
    ids_to_write.add(tmp_col)
    ids_to_write.add(tmp_scene)

    # ensure directory exists
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # Call write with a set (correct API)
    try:
        bpy.data.libraries.write(out_path, ids_to_write, compress=compress)
        wrote_ok = True
        print("  Write success.")
    except Exception as e:
        wrote_ok = False
        print(f"  Error writing .blend: {e}")

    # Cleanup: unlink tmp collection from scene
    try:
        tmp_scene.collection.children.unlink(tmp_col)
    except Exception:
        pass

    # Remove duplicated objects
    for new_obj in created_objects:
        try:
            # unlink from any collections then remove
            for c in list(new_obj.users_collection):
                try:
                    c.objects.unlink(new_obj)
                except Exception:
                    pass
            if new_obj.name in bpy.data.objects:
                bpy.data.objects.remove(new_obj, do_unlink=True)
        except Exception:
            pass

    # Remove duplicated materials/images/meshes etc.
    for mat in created_materials:
        try:
            if mat.name in bpy.data.materials:
                bpy.data.materials.remove(mat, do_unlink=True)
        except Exception:
            pass
    for img in created_images:
        try:
            if img.name in bpy.data.images:
                bpy.data.images.remove(img, do_unlink=True)
        except Exception:
            pass
    for m in created_meshes:
        try:
            if m.name in bpy.data.meshes:
                bpy.data.meshes.remove(m, do_unlink=True)
        except Exception:
            pass
    for c in created_curves:
        try:
            if c.name in bpy.data.curves:
                bpy.data.curves.remove(c, do_unlink=True)
        except Exception:
            pass
    for a in created_armatures:
        try:
            if a.name in bpy.data.armatures:
                bpy.data.armatures.remove(a, do_unlink=True)
        except Exception:
            pass
    for cam in created_cameras:
        try:
            if cam.name in bpy.data.cameras:
                bpy.data.cameras.remove(cam, do_unlink=True)
        except Exception:
            pass
    for l in created_lights:
        try:
            if l.name in bpy.data.lights:
                bpy.data.lights.remove(l, do_unlink=True)
        except Exception:
            pass
    for f in created_fonts:
        try:
            if f.name in bpy.data.fonts:
                bpy.data.fonts.remove(f, do_unlink=True)
        except Exception:
            pass

    # remove tmp collection and tmp scene
    try:
        bpy.data.collections.remove(tmp_col, do_unlink=True)
    except Exception:
        pass
    try:
        bpy.data.scenes.remove(tmp_scene, do_unlink=True)
    except Exception:
        pass

    return wrote_ok

def _cleanup_temp_objects(tmp_col, created_objects, created_meshes, created_materials, created_images):
    try:
        for new_obj in list(created_objects):
            for c in list(new_obj.users_collection):
                try:
                    c.objects.unlink(new_obj)
                except Exception:
                    pass
            try:
                if new_obj.name in bpy.data.objects:
                    bpy.data.objects.remove(new_obj, do_unlink=True)
            except Exception:
                pass
    except Exception:
        pass
    for mat in created_materials:
        try:
            if mat.name in bpy.data.materials:
                bpy.data.materials.remove(mat, do_unlink=True)
        except Exception:
            pass
    for img in created_images:
        try:
            if img.name in bpy.data.images:
                bpy.data.images.remove(img, do_unlink=True)
        except Exception:
            pass
    for m in created_meshes:
        try:
            if m.name in bpy.data.meshes:
                bpy.data.meshes.remove(m, do_unlink=True)
        except Exception:
            pass
    try:
        bpy.data.collections.remove(tmp_col, do_unlink=True)
    except Exception:
        pass

def main(out_dir=None):
    if out_dir is None:
        out_dir = get_default_outdir()
    out_dir = os.path.expanduser(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    if USE_SCENE_CHILDREN_ONLY:
        scene = bpy.context.scene
        candidates = list(scene.collection.children)
        print(f"Exporting {len(candidates)} scene child collection(s).")
    else:
        candidates = list(bpy.data.collections)
        print(f"Exporting {len(candidates)} bpy.data.collections collection(s).")

    exported = []
    skipped = []
    for col in candidates:
        safe = sanitize_filename(col.name)
        filename = f"{safe}.blend"
        out_path = os.path.join(out_dir, filename)
        idx = 1
        base, ext = os.path.splitext(out_path)
        while os.path.exists(out_path):
            out_path = f"{base}_{idx}{ext}"
            idx += 1

        ok = write_collection_with_copies(col, out_path, compress=COMPRESS, allow_empty=EXPORT_EMPTY_COLLECTIONS)
        if ok:
            exported.append(out_path)
        else:
            skipped.append(col.name)

    print("\n--- Export summary ---")
    print(f" Exported: {len(exported)}")
    for p in exported:
        print("  -", p)
    print(f" Skipped: {len(skipped)}")
    for s in skipped:
        print("  -", s)

if __name__ == "__main__":
    outdir = OUT_DIR if OUT_DIR else get_default_outdir()
    print("Output directory:", outdir)
    main(outdir)
    print("Finished.")
