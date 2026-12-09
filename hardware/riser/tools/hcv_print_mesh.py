from collections import Counter
from pathlib import Path
import struct
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.StlAPI import StlAPI_Writer


CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
RELTYPE = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
PART = "3D/3dmodel.model"


def check_mesh(points, faces):
    assert len(points) and len(faces)
    assert np.min(faces) >= 0 and np.max(faces) < len(points)
    tris = points[faces]
    cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    assert (np.linalg.norm(cross, axis=1) > 1e-8).all()
    edges = Counter((int(face[i]), int(face[(i + 1) % 3])) for face in faces for i in range(3))
    assert set(edges.values()) == {1}
    assert all((b, a) in edges for (a, b) in edges)
    signed_volume = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6
    assert signed_volume > 0
    return signed_volume


def mesh_solid(shape, scratch):
    BRepMesh_IncrementalMesh(shape, 0.025, False, 0.10, True)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    assert writer.Write(shape, str(scratch))
    raw = scratch.read_bytes()
    count = struct.unpack_from("<I", raw, 80)[0]
    assert len(raw) == 84 + count * 50
    tris = np.array([row[3:12] for row in struct.iter_unpack("<12fH", raw[84:])], dtype=float)
    # Weld the tessellated edges using 1 micron coordinate resolution.
    points, indices = np.unique(np.round(tris.reshape(-1, 3), 3), axis=0, return_inverse=True)
    faces = indices.reshape(-1, 3)
    check_mesh(points, faces)
    return points, faces


def write_3mf(path, parts):
    model = ET.Element("model", xmlns=CORE, unit="millimeter")
    resources = ET.SubElement(model, "resources")
    build = ET.SubElement(model, "build")
    for i, (name, points, faces) in enumerate(parts, 1):
        obj = ET.SubElement(resources, "object", id=str(i), type="model", name=name)
        mesh = ET.SubElement(obj, "mesh")
        vertices = ET.SubElement(mesh, "vertices")
        triangles = ET.SubElement(mesh, "triangles")
        for x, y, z in points:
            ET.SubElement(vertices, "vertex", x=f"{x:.3f}", y=f"{y:.3f}", z=f"{z:.3f}")
        for a, b, c in faces:
            ET.SubElement(triangles, "triangle", v1=str(a), v2=str(b), v3=str(c))
        ET.SubElement(build, "item", objectid=str(i))
    rel = ET.Element("Relationships", xmlns=RELS)
    ET.SubElement(rel, "Relationship", Target="/" + PART, Type=RELTYPE, Id="rel0")
    ct = ET.Element("Types", xmlns=TYPES)
    ET.SubElement(ct, "Default", Extension="rels",
                  ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(ct, "Default", Extension="model",
                  ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml")
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        for name, xml in (("[Content_Types].xml", ct), ("_rels/.rels", rel), (PART, model)):
            z.writestr(name, ET.tostring(xml, encoding="utf-8", xml_declaration=True))


def inspect_3mf(path):
    with ZipFile(path) as z:
        assert z.testzip() is None
        rel = ET.fromstring(z.read("_rels/.rels")).find(f"{{{RELS}}}Relationship")
        assert rel.attrib["Type"] == RELTYPE
        model = ET.fromstring(z.read(rel.attrib["Target"].lstrip("/")))
    assert model.attrib["unit"] == "millimeter"
    ns = {"m": CORE}
    objects = list(model.findall("./m:resources/m:object", ns))
    assert [x.attrib["objectid"] for x in model.findall("./m:build/m:item", ns)] == [x.attrib["id"] for x in objects]
    output = []
    for obj in objects:
        points = np.array([[float(v.attrib[key]) for key in ("x", "y", "z")] for v in
                           obj.findall("./m:mesh/m:vertices/m:vertex", ns)])
        faces = np.array([[int(t.attrib[key]) for key in ("v1", "v2", "v3")] for t in
                          obj.findall("./m:mesh/m:triangles/m:triangle", ns)])
        output.append((obj.attrib["name"], points, faces, check_mesh(points, faces)))
    return output
