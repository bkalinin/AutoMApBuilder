using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using CarXMapCombiner;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
#if !UNITY_6000_0_OR_NEWER
using UnityEngine.Rendering.HighDefinition;
#endif
using UnityEngine.SceneManagement;

// Run in a disposable project, with the preparation code and bridge report contracts.
public static class SunlightChecks
{
    static void Require(bool value, string message)
    { if (!value) throw new Exception("Sunlight check: " + message); }

    static Light Make(Scene scene, string name, LightType type, float intensity)
    {
        var obj = new GameObject(name);
        SceneManager.MoveGameObjectToScene(obj, scene);
        var light = obj.AddComponent<Light>();
        light.type = type;
        light.intensity = intensity;
        return light;
    }

    public static void Run()
    {
        var errors = new List<string>();
        Application.LogCallback capture = (message, stack, type) =>
        { if (type == LogType.Error || type == LogType.Exception || type == LogType.Assert) errors.Add(message); };
        Application.logMessageReceived += capture;
        string resultPath = Path.Combine(Application.dataPath, "../sunlight-result.txt");
        try
        {
            Scene scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            var high = Make(scene, "Directional Light", LightType.Directional, 16309.391f);
            var low = Make(scene, "Low", LightType.Directional, 70);
            var limit = Make(scene, "At limit", LightType.Directional, 100);
            var edge = Make(scene, "Above limit", LightType.Directional, 100.001f);
            var dark = Make(scene, "Dark", LightType.Directional, 0);
            var inactive = Make(scene, "Inactive", LightType.Directional, 500);
            inactive.gameObject.SetActive(false);
            inactive.enabled = false;
            var point = Make(scene, "Point", LightType.Point, 9000);
            var spot = Make(scene, "Spot", LightType.Spot, 9000);
            int expected = 4; // High, edge, inactive and prefab instance.
#if !UNITY_6000_0_OR_NEWER
            var hdLight = Make(scene, "HDRP sun", LightType.Directional, 1);
            var hd = hdLight.gameObject.AddComponent<HDAdditionalLightData>();
            hd.SetIntensity(16309.391f, LightUnit.Lux);
            ++expected;
#endif
            high.color = Color.yellow;
            high.shadows = LightShadows.Soft;
            high.transform.rotation = Quaternion.Euler(50, -30, 0);
            var rotation = high.transform.rotation;
            var prefab = Make(scene, "Prefab sun", LightType.Directional, 8000);
            const string prefabPath = "Assets/sunlight-fixture.prefab";
            PrefabUtility.SaveAsPrefabAssetAndConnect(prefab.gameObject, prefabPath, InteractionMode.AutomatedAction);
            byte[] prefabBytes = File.ReadAllBytes(prefabPath);
            const string scenePath = "Assets/sunlight-fixture.unity";
            EditorSceneManager.SaveScene(scene, scenePath);
            Scene other = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Additive);
            var unrelated = Make(other, "Other scene", LightType.Directional, 6000);
            SceneManager.SetActiveScene(scene);
            var report = new MapFixReport();
            Require(SunlightPreparation.Apply(scene, report) == expected, "changed light count");
            Require(high.intensity == 100 && edge.intensity == 100 && inactive.intensity == 100
                && prefab.intensity == 100, "high intensities reduced to 100");
            Require(low.intensity == 70 && limit.intensity == 100 && dark.intensity == 0,
                "values at/below limit preserved");
            Require(point.intensity == 9000 && spot.intensity == 9000 && unrelated.intensity == 6000,
                "other light types and loaded scenes unchanged");
            Require(!inactive.enabled && !inactive.gameObject.activeSelf && high.color == Color.yellow
                && high.shadows == LightShadows.Soft && high.transform.rotation == rotation,
                "activation, color, shadows and direction preserved");
#if !UNITY_6000_0_OR_NEWER
            Require(hd.intensity == 100 && hdLight.intensity == 100, "both HDRP 16 intensity fields fixed");
#endif
            Require(report.status == "WARNING" && report.warnings.Count == expected
                && report.warnings.Any(w => w.asset == scenePath && w.context == "Directional Light"
                    && w.issue.Contains("16309.391 Lux -> 100 Lux")), "warning identifies object and before/after values: " + JsonUtility.ToJson(report));
            var again = new MapFixReport();
            Require(SunlightPreparation.Apply(scene, again) == 0 && again.changes.Count == 0
                && again.warnings.Count == 0, "idempotence");
            EditorSceneManager.SaveScene(scene);
            Require(prefabBytes.SequenceEqual(File.ReadAllBytes(prefabPath)), "source prefab untouched");
            scene = EditorSceneManager.OpenScene(scenePath, OpenSceneMode.Single);
            var saved = scene.GetRootGameObjects().SelectMany(o => o.GetComponentsInChildren<Light>(true))
                .ToDictionary(l => l.name);
            Require(saved["Directional Light"].intensity == 100 && saved["Prefab sun"].intensity == 100
                && saved["Inactive"].intensity == 100 && saved["Above limit"].intensity == 100,
                "scene and prefab overrides survive reload");
#if !UNITY_6000_0_OR_NEWER
            Require(saved["HDRP sun"].GetComponent<HDAdditionalLightData>().intensity == 100,
                "HDRP intensity survives reload");
#endif
            Require(SunlightPreparation.Apply(scene, new MapFixReport()) == 0, "reload does not restore high values");
            Require(errors.Count == 0, string.Join("\n", errors));
            File.WriteAllText(resultPath, "PASS: threshold, unchanged low/point/spot lights, inactive objects, scene scope, prefab and scene persistence, warnings, idempotence");
            Debug.Log("SUNLIGHT CHECKS PASS");
            EditorApplication.Exit(0);
        }
        catch (Exception error)
        {
            File.WriteAllText(resultPath, error.ToString());
            Debug.LogException(error);
            EditorApplication.Exit(1);
        }
        finally { Application.logMessageReceived -= capture; }
    }
}
