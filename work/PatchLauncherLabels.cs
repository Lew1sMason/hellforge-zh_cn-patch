using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Mono.Cecil;
using Mono.Cecil.Cil;

static class PatchLauncherLabels
{
    static MethodReference StringMethod(ModuleDefinition module, string name, TypeReference result,
        bool instance, params TypeReference[] arguments)
    {
        var method = new MethodReference(name, result, module.TypeSystem.String) { HasThis = instance };
        foreach (var argument in arguments) method.Parameters.Add(new ParameterDefinition(argument));
        return method;
    }

    static MethodDefinition Method(TypeDefinition type, string name, TypeReference result,
        params TypeReference[] arguments)
    {
        var method = new MethodDefinition(name, MethodAttributes.Assembly | MethodAttributes.Static, result);
        foreach (var argument in arguments) method.Parameters.Add(new ParameterDefinition(argument));
        type.Methods.Add(method);
        return method;
    }

    // Emit an ordinal binary search over the fixed labels. Unknown strings pass through unchanged.
    static void EmitLookup(ILProcessor il, MethodReference compare, KeyValuePair<string, string>[] labels,
        int first, int end, Instruction fallback, VariableDefinition order)
    {
        if (first == end)
        {
            il.Emit(OpCodes.Br, fallback);
            return;
        }
        int pivot = first + (end - first) / 2;
        var unequal = il.Create(OpCodes.Ldloc, order);
        var lower = il.Create(OpCodes.Nop);
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Ldstr, labels[pivot].Key);
        il.Emit(OpCodes.Call, compare);
        il.Emit(OpCodes.Stloc, order);
        il.Emit(OpCodes.Ldloc, order);
        il.Emit(OpCodes.Brtrue, unequal);
        il.Emit(OpCodes.Ldstr, labels[pivot].Value);
        il.Emit(OpCodes.Ret);
        il.Append(unequal);
        il.Emit(OpCodes.Ldc_I4_0);
        il.Emit(OpCodes.Blt, lower);
        EmitLookup(il, compare, labels, pivot + 1, end, fallback, order);
        il.Append(lower);
        EmitLookup(il, compare, labels, first, pivot, fallback, order);
    }

    static MethodDefinition AddLookup(TypeDefinition type, KeyValuePair<string, string>[] labels,
        bool separateFallback = false)
    {
        var ts = type.Module.TypeSystem;
        var method = Method(type, "Display", ts.String, separateFallback ? new[] { ts.String, ts.String } : new[] { ts.String });
        var order = new VariableDefinition(ts.Int32);
        method.Body.Variables.Add(order);
        var il = method.Body.GetILProcessor();
        var fallback = il.Create(separateFallback ? OpCodes.Ldarg_1 : OpCodes.Ldarg_0);
        var compare = StringMethod(type.Module, "CompareOrdinal", ts.Int32, false, ts.String, ts.String);
        EmitLookup(il, compare, labels, 0, labels.Length, fallback, order);
        il.Append(fallback);
        il.Emit(OpCodes.Ret);
        return method;
    }

    static MethodDefinition AddSearch(TypeDefinition type, MethodReference display, MethodReference contains)
    {
        var ts = type.Module.TypeSystem;
        var method = Method(type, "ContainsDisplayName", ts.Boolean, ts.String, ts.String,
            contains.Parameters[1].ParameterType);
        var il = method.Body.GetILProcessor();
        var found = il.Create(OpCodes.Ldc_I4_1);
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Ldarg_1);
        il.Emit(OpCodes.Ldarg_2);
        il.Emit(OpCodes.Callvirt, contains);
        il.Emit(OpCodes.Brtrue, found);
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Call, display);
        il.Emit(OpCodes.Ldarg_1);
        il.Emit(OpCodes.Ldarg_2);
        il.Emit(OpCodes.Callvirt, contains);
        il.Emit(OpCodes.Ret);
        il.Append(found);
        il.Emit(OpCodes.Ret);
        return method;
    }

    // These lists are assembled from the fixed enemy and subfaction catalog with ", " as separator.
    static MethodDefinition AddList(TypeDefinition type, MethodReference display)
    {
        var module = type.Module;
        var ts = module.TypeSystem;
        var strings = new ArrayType(ts.String);
        var options = new TypeReference("System", "StringSplitOptions", module, ts.CoreLibrary, true);
        var split = StringMethod(module, "Split", strings, true, ts.String, options);
        var join = StringMethod(module, "Join", ts.String, false, ts.String, strings);
        var method = Method(type, "DisplayList", ts.String, ts.String);
        var values = new VariableDefinition(strings);
        var index = new VariableDefinition(ts.Int32);
        method.Body.Variables.Add(values);
        method.Body.Variables.Add(index);
        var il = method.Body.GetILProcessor();
        var body = il.Create(OpCodes.Ldloc, values);
        var check = il.Create(OpCodes.Ldloc, index);
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Ldstr, ", ");
        il.Emit(OpCodes.Ldc_I4_0);
        il.Emit(OpCodes.Callvirt, split);
        il.Emit(OpCodes.Stloc, values);
        il.Emit(OpCodes.Ldc_I4_0);
        il.Emit(OpCodes.Stloc, index);
        il.Emit(OpCodes.Br, check);
        il.Append(body);
        il.Emit(OpCodes.Ldloc, index);
        il.Emit(OpCodes.Ldloc, values);
        il.Emit(OpCodes.Ldloc, index);
        il.Emit(OpCodes.Ldelem_Ref);
        il.Emit(OpCodes.Call, display);
        il.Emit(OpCodes.Stelem_Ref);
        il.Emit(OpCodes.Ldloc, index);
        il.Emit(OpCodes.Ldc_I4_1);
        il.Emit(OpCodes.Add);
        il.Emit(OpCodes.Stloc, index);
        il.Append(check);
        il.Emit(OpCodes.Ldloc, values);
        il.Emit(OpCodes.Ldlen);
        il.Emit(OpCodes.Conv_I4);
        il.Emit(OpCodes.Blt, body);
        il.Emit(OpCodes.Ldstr, "、");
        il.Emit(OpCodes.Ldloc, values);
        il.Emit(OpCodes.Call, join);
        il.Emit(OpCodes.Ret);
        return method;
    }

    static IEnumerable<MethodDefinition> AllMethods(TypeDefinition type)
    {
        return type.Methods.Concat(type.NestedTypes.SelectMany(AllMethods));
    }

    static bool Calls(Instruction instruction, string type, string method)
    {
        var call = instruction.Operand as MethodReference;
        return call != null && call.Name == method &&
            (call.DeclaringType.Name == type || call.DeclaringType.FullName == type);
    }

    static void Insert(MethodDefinition method, Func<Instruction, bool> filter,
        MethodReference transform, int count)
    {
        var sites = method.Body.Instructions.Where(filter).ToArray();
        if (sites.Length != count)
            throw new InvalidDataException(method.FullName + ": expected " + count + " sites, found " + sites.Length);
        var il = method.Body.GetILProcessor();
        foreach (var site in sites) il.InsertAfter(site, il.Create(OpCodes.Call, transform));
        WidenBranches(method);
    }

    static void WidenBranches(MethodDefinition method)
    {
        // Widen short branches before Cecil recomputes offsets for the longer method bodies.
        foreach (var instruction in method.Body.Instructions)
            if (instruction.OpCode.OperandType == OperandType.ShortInlineBrTarget)
                instruction.OpCode = LongBranches[instruction.OpCode];
    }

    static readonly Dictionary<OpCode, OpCode> LongBranches = new Dictionary<OpCode, OpCode> {
        {OpCodes.Br_S, OpCodes.Br}, {OpCodes.Brfalse_S, OpCodes.Brfalse}, {OpCodes.Brtrue_S, OpCodes.Brtrue},
        {OpCodes.Beq_S, OpCodes.Beq}, {OpCodes.Bne_Un_S, OpCodes.Bne_Un}, {OpCodes.Bge_S, OpCodes.Bge},
        {OpCodes.Bge_Un_S, OpCodes.Bge_Un}, {OpCodes.Bgt_S, OpCodes.Bgt}, {OpCodes.Bgt_Un_S, OpCodes.Bgt_Un},
        {OpCodes.Ble_S, OpCodes.Ble}, {OpCodes.Ble_Un_S, OpCodes.Ble_Un}, {OpCodes.Blt_S, OpCodes.Blt},
        {OpCodes.Blt_Un_S, OpCodes.Blt_Un}, {OpCodes.Leave_S, OpCodes.Leave}
    };

    static void PatchModCards(ModuleDefinition module, MethodDefinition[] methods, string path)
    {
        var labels = new SortedDictionary<string, string>(StringComparer.Ordinal);
        foreach (var line in File.ReadLines(path, Encoding.UTF8))
        {
            var row = line.Split('\t');
            labels.Add(row[0] + "\t" + row[1], row[2]);
        }
        var type = new TypeDefinition("HellForge.Launcher", "ChineseBundledModLabels",
            TypeAttributes.NotPublic | TypeAttributes.Abstract | TypeAttributes.Sealed, module.TypeSystem.Object);
        module.Types.Add(type);
        var lookup = AddLookup(type, labels.ToArray(), true);
        var text = module.TypeSystem.String;
        var display = Method(type, "DisplayModText", text, text, text);
        var concat = StringMethod(module, "Concat", text, false, text, text, text);
        var il = display.Body.GetILProcessor();
        il.Emit(OpCodes.Ldarg_1);
        il.Emit(OpCodes.Ldstr, "\t");
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Call, concat);
        il.Emit(OpCodes.Ldarg_0);
        il.Emit(OpCodes.Call, lookup);
        il.Emit(OpCodes.Ret);

        var rowMethod = methods.Single(m => m.Name == "ModRow");
        var getId = (MethodReference)rowMethod.Body.Instructions.First(i => Calls(i, "ModManifest", "get_Id")).Operand;
        foreach (var method in new[] { rowMethod, methods.Single(m => m.Name == "Details" &&
            m.Parameters.Count != 0 && m.Parameters[0].ParameterType.Name == "ModManifest") })
        {
            var sites = method.Body.Instructions.Where(i => Calls(i, "ModManifest", "get_Name") ||
                Calls(i, "ModManifest", "get_Description")).ToArray();
            int expected = method == rowMethod ? 4 : 2;
            if (sites.Length != expected)
                throw new InvalidDataException(method.FullName + ": expected " + expected + " display getters, found " + sites.Length);
            var body = method.Body.GetILProcessor();
            foreach (var site in sites)
            {
                var mod = body.Create(OpCodes.Ldarg_1);
                var id = body.Create(OpCodes.Callvirt, getId);
                body.InsertAfter(site, mod);
                body.InsertAfter(mod, id);
                body.InsertAfter(id, body.Create(OpCodes.Call, display));
            }
            WidenBranches(method);
        }
        Console.WriteLine("Localized " + labels.Count + " bundled mod card labels.");
    }

    static void Main(string[] args)
    {
        var labels = new SortedDictionary<string, string>(StringComparer.Ordinal);
        foreach (var line in File.ReadLines(args[2], Encoding.UTF8))
        {
            var values = line.Split('\t');
            labels.Add(values[0], values[1]);
        }
        using (var module = ModuleDefinition.ReadModule(args[0], new ReaderParameters { InMemory = true }))
        {
            var window = module.GetType("HellForge.Launcher.MainWindow");
            var methods = AllMethods(window).ToArray();
            var type = new TypeDefinition("HellForge.Launcher", "ChinesePlanetLabels",
                TypeAttributes.NotPublic | TypeAttributes.Abstract | TypeAttributes.Sealed, module.TypeSystem.Object);
            module.Types.Add(type);
            var display = AddLookup(type, labels.ToArray());
            var list = AddList(type, display);
            var matches = methods.Single(m => m.Name == "Matches");
            var searchSites = matches.Body.Instructions.Where(i => Calls(i, "System.String", "Contains")).ToArray();
            if (searchSites.Length != 2) throw new InvalidDataException("Expected two planet search fields");
            var search = AddSearch(type, display, (MethodReference)searchSites[0].Operand);
            foreach (var site in searchSites) { site.OpCode = OpCodes.Call; site.Operand = search; }

            var planetFields = new Dictionary<string, int> {
                {"InitializePlanets", 1}, {"PlanetTip", 2}, {"PaintPlanets", 1}, {"ShowPlanetPanel", 1},
                {"<ShowPlanetPanel>b__1", 1}, {"ShowPlanetSummary", 1}, {"SavePlanet", 1}
            };
            foreach (var pair in planetFields)
                Insert(methods.Single(m => m.Name == pair.Key), i => Calls(i, "PlanetInfo", "get_Name"), display, pair.Value);
            var panel = methods.Single(m => m.Name == "ShowPlanetPanel");
            Insert(panel, i => Calls(i, "PlanetInfo", "get_Sector"), display, 1);
            Insert(panel, i => Calls(i, "System.String", "Replace"), display, 1);
            var summary = methods.Single(m => m.Name == "ShowPlanetSummary");
            Insert(summary, i => i.OpCode == OpCodes.Ldfld && ((FieldReference)i.Operand).Name == "planetSource",
                display, 1);

            foreach (var name in new[] { "FactionName", "AddEnemyChoice", "AddSubfactionChoice", "AddGroupChoice" })
                Insert(methods.Single(m => m.Name == name), i => {
                    var call = i.Operand as MethodReference;
                    return call != null && call.Name == "get_Name" && call.DeclaringType.Namespace == "HellForge.Core";
                }, display, 1);

            var describe = methods.Single(m => m.Name == "Describe" && m.Parameters.Count == 2 &&
                m.Parameters[0].ParameterType.Name == "PlanetInfo");
            var joins = describe.Body.Instructions.Where(i => Calls(i, "System.String", "Join") &&
                ((MethodReference)i.Operand).Parameters.Count == 2 &&
                ((MethodReference)i.Operand).Parameters[1].ParameterType.FullName.Contains("IEnumerable")).ToArray();
            if (joins.Length != 4) throw new InvalidDataException("Expected three name lists and one sentence join");
            Insert(describe, i => Array.IndexOf(joins, i) >= 0 && i != joins[3], list, 3);
            PatchModCards(module, methods, args[3]);
            module.Write(args[1]);
            Console.WriteLine("Localized planet display and bilingual search with " + labels.Count + " labels.");
        }
    }
}
