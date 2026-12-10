"""Shared browser adapters for NiceGUI's old and new Three.js scene interfaces."""

THREE_SCENE_IMPORT = """
const sceneModule = await import('nicegui-scene');
const {THREE} = sceneModule.default ?? sceneModule;
"""

THREE_SCENE_OBJECTS = """
function sceneMesh(object) {
    return object?.isObject3D ? object : object?.mesh;
}
async function readySceneMesh(scene, id) {
    const object = scene?.objects?.get(id);
    if (!object) return;
    // Newer NiceGUI creates meshes asynchronously and stores them in records.
    await object.ready_promise;
    if (scene.objects.get(id) !== object) return;
    return sceneMesh(object);
}
"""
