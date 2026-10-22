using System;
using System.Collections.Generic;
using System.IO;
using UnityEditor;
using UnityEngine;
using CarXMapCombiner;

// Native Material API checks in an isolated, package-free Unity project.
public static class MaterialVariantChecks
{
    static void Require(bool value, string message) { if (!value) throw new Exception(message); }
    public static void Run()
    {
        var errors = new List<string>();
        Application.LogCallback capture = (message, stack, type) =>
        { if (type == LogType.Error || type == LogType.Exception || type == LogType.Assert) errors.Add(message); };
        Application.logMessageReceived += capture;
        string result = Path.Combine(Application.dataPath, "../variant-result.txt");
        try
        {
            var texture = new Texture2D(2, 2);
            AssetDatabase.CreateAsset(texture, "Assets/variant-texture.asset");
            var parent = new Material(Shader.Find("Standard"));
            parent.SetTexture("_MainTex", texture);
            parent.SetTextureScale("_MainTex", new Vector2(2, 3));
            parent.SetColor("_Color", Color.green);
            parent.SetFloat("_Cutoff", .37f);
            parent.SetFloat("_Mode", 1);
            parent.EnableKeyword("_ALPHATEST_ON");
            AssetDatabase.CreateAsset(parent, "Assets/variant-parent.mat");
            var middle = new Material(parent) { parent = parent };
            AssetDatabase.CreateAsset(middle, "Assets/variant-middle.mat");
            middle.SetTextureOffset("_MainTex", new Vector2(.1f, .2f));
            var child = new Material(middle) { parent = middle };
            const string childPath = "Assets/variant-child.mat";
            AssetDatabase.CreateAsset(child, childPath);
            child.SetTextureScale("_MainTex", new Vector2(7, 8));
            child.SetFloat("_Cutoff", .42f);
            AssetDatabase.SaveAssets();
            string guid = AssetDatabase.AssetPathToGUID(childPath);
            string parentBefore = File.ReadAllText("Assets/variant-parent.mat");
            string middleBefore = File.ReadAllText("Assets/variant-middle.mat");
            Require(child.isVariant && child.parent == middle, "nested variant fixture");
            Require(child.IsKeywordEnabled("_ALPHATEST_ON"), "cutout keyword fixture before flatten");
            Require(MaterialShaderConversion.FlattenVariant(child) == middle, "flatten reports old parent");
            Require(!child.isVariant && child.parent == null, "variant becomes standalone");
            Require(child.GetTexture("_MainTex") == texture && child.GetColor("_Color") == Color.green,
                "inherited texture and color preserved");
            Require(child.GetTextureScale("_MainTex") == new Vector2(7, 8)
                && child.GetTextureOffset("_MainTex") == new Vector2(.1f, .2f)
                && Mathf.Approximately(child.GetFloat("_Cutoff"), .42f), "nested UV and local cutoff overrides preserved");
            Require(child.IsKeywordEnabled("_ALPHATEST_ON"), "inherited keyword preserved");
            EditorUtility.SetDirty(child);
            AssetDatabase.SaveAssets();
            AssetDatabase.ImportAsset(childPath, ImportAssetOptions.ForceUpdate);
            child = AssetDatabase.LoadAssetAtPath<Material>(childPath);
            Require(!child.isVariant && AssetDatabase.AssetPathToGUID(childPath) == guid
                && child.GetTexture("_MainTex") == texture && child.GetTextureScale("_MainTex") == new Vector2(7, 8),
                "flattened values and GUID survive save/reload");
            Require(MaterialShaderConversion.FlattenVariant(child) == null, "flatten is idempotent");
            var copy = new Material(middle);
            MaterialShaderConversion.FlattenVariant(copy);
            copy.shader = Shader.Find("Unlit/Texture");
            Require(!copy.isVariant && copy.shader.name == "Unlit/Texture" && copy.GetTexture("_MainTex") == texture,
                "map-only copy can change shader while retaining inherited texture");
            Require(middle.isVariant && middle.parent == parent && parent.shader.name == "Standard"
                && File.ReadAllText("Assets/variant-parent.mat") == parentBefore
                && File.ReadAllText("Assets/variant-middle.mat") == middleBefore, "source hierarchy remains unchanged");

            const string shaderPath = "Assets/TypedInput.shader";
            File.WriteAllText(shaderPath, "Shader \"Hidden/VariantChecks/TypedInput\" { Properties { "
                + "_BaseColorMap(\"Base\",2D)=\"white\" {} _MainTex(\"Legacy scalar\",Float)=0 "
                + "} SubShader { Pass {} } }");
            AssetDatabase.ImportAsset(shaderPath, ImportAssetOptions.ForceSynchronousImport);
            var typed = new Material(AssetDatabase.LoadAssetAtPath<Shader>(shaderPath));
            typed.SetTexture("_BaseColorMap", texture);
            var inputs = new MaterialShaderInputs(typed);
            Require(typed.HasProperty("_MainTex") && !MaterialShaderInputs.HasTexture(typed, "_MainTex")
                && !inputs.Texture("_MainTex", out _), "non-texture property is never read as a texture");
            Require(!inputs.Texture("_UnlitColorMap", out _) && inputs.Texture("_BaseColorMap", out var value)
                && value.texture == texture, "missing property skipped; real texture preserved");
            Require(errors.Count == 0, "unexpected Unity errors: " + string.Join("; ", errors));
            File.WriteAllText(result, "PASS: nested inheritance, overrides, texture/UV/color/cutoff/keyword preservation, GUID/reload, copies, idempotence, typed inputs, no Unity errors");
            EditorApplication.Exit(0);
        }
        catch (Exception error)
        {
            File.WriteAllText(result, error.ToString());
            Debug.LogException(error);
            EditorApplication.Exit(1);
        }
        finally { Application.logMessageReceived -= capture; }
    }
}
