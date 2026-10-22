using System;
using System.Globalization;
using System.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
#if !UNITY_6000_0_OR_NEWER
using UnityEngine.Rendering.HighDefinition;
#endif
using UnityEngine.SceneManagement;

namespace CarXMapCombiner
{
    public static class SunlightPreparation
    {
        // CarX map preparation policy, not a universal HDRP lighting limit.
        public const float MaximumLux = 100f;
        static string Number(float value) => ((double)value).ToString("0.###", CultureInfo.InvariantCulture);
        static void Save(Component component)
        {
            EditorUtility.SetDirty(component);
            if (PrefabUtility.IsPartOfPrefabInstance(component))
                PrefabUtility.RecordPrefabInstancePropertyModifications(component);
        }

        public static int Apply(Scene scene, MapFixReport report)
        {
            int count = 0;
            var lights = scene.GetRootGameObjects().SelectMany(root => root.GetComponentsInChildren<Light>(true))
                .Where(light => light.type == LightType.Directional)
                .OrderBy(light => MapFixes.ObjectPath(light.transform), StringComparer.Ordinal);
            foreach (var light in lights)
            {
                float oldLight = light.intensity; // Directional Light uses Lux in both supported Unity versions.
                float before = oldLight;
#if !UNITY_6000_0_OR_NEWER
                var hd = light.GetComponent<HDAdditionalLightData>();
                if (hd != null) before = Mathf.Max(before, hd.intensity);
#endif
                if (!(before > MaximumLux)) continue;
                string context = MapFixes.ObjectPath(light.transform);
                const string reason = "High directional light intensity; apply CarX map limit of 100 Lux";
#if !UNITY_6000_0_OR_NEWER
                // HDRP 16 keeps an additional intensity field, which would otherwise restore the old value.
                if (hd != null)
                {
                    string old = Number(hd.intensity);
                    hd.SetIntensity(MaximumLux, LightUnit.Lux);
                    Save(hd);
                    report.Record(scene.path, context + " / HDAdditionalLightData.intensity (Lux)", old, Number(hd.intensity), reason);
                    if (hd.intensity != MaximumLux)
                        throw new JobException("HDRP did not retain the sunlight correction: " + context);
                }
#endif
                // HDRP 17 stores intensity directly on Light; also synchronize HDRP 16's native component.
                light.intensity = MaximumLux;
                Save(light);
                EditorSceneManager.MarkSceneDirty(scene);
                if (light.intensity != MaximumLux)
                    throw new JobException("Light did not retain the sunlight correction: " + context);
                report.Record(scene.path, context + " / Light.intensity (Lux)", Number(oldLight), Number(MaximumLux), reason);
                report.Warn(scene.path, context, "High directional light intensity corrected: "
                    + Number(before) + " Lux -> " + Number(MaximumLux) + " Lux.");
                ++count;
            }
            return count;
        }
    }
}
