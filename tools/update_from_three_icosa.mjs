// Copies the brush shaders, textures and settings from a three-icosa checkout.
// Usage: node tools/update_from_three_icosa.mjs [path to three-icosa]
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const source = path.resolve(process.argv[2] ?? path.join(repo, '..', 'three-icosa'));
const target = path.join(repo, 'open_brush_materials', 'data');
const url = (...parts) => pathToFileURL(path.join(source, ...parts)).href;

// The settings aren't exported, so load a temporary copy of the module that does export them
let code = fs.readFileSync(path.join(source, 'src', 'TiltShaderLoader.js'), 'utf8')
    .replace("from 'three'", `from '${url('node_modules', 'three', 'build', 'three.module.js')}'`)
    .replace(/from '\.\/(\w+)\.js'/g, (_, name) => `from '${url('src', `${name}.js`)}'`);
code += '\nexport { tiltBrushMaterialParams, brushTextureSettings, brushMaterialSettings };\n';
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'three-icosa-'));
const file = path.join(folder, 'loader.mjs');
fs.writeFileSync(file, code);
const loaded = await import(pathToFileURL(file).href);
fs.rmSync(folder, { recursive: true });

const plain = (value) => {
    if (value === null || typeof value !== 'object') return value;
    if (Array.isArray(value)) return value.map(plain);
    if (typeof value.toArray === 'function') return value.toArray();
    return undefined;
};
const loader = new loaded.TiltShaderLoader();
const guids = [...new Set(code.match(/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/g))];

fs.rmSync(target, { recursive: true, force: true });
fs.mkdirSync(path.join(target, 'shaders'), { recursive: true });
fs.mkdirSync(path.join(target, 'textures'));
const exists = (file) => fs.existsSync(path.join(source, 'brushes', file));
const copy = (from, folderName) => {
    const name = path.basename(from);
    fs.copyFileSync(path.join(source, 'brushes', from), path.join(target, folderName, name));
    return name;
};

const brushes = {};
for (const [name, params] of Object.entries(loaded.tiltBrushMaterialParams)) {
    if (/^(Environment|Pbr|Svg)/.test(name)) continue; // Not brushes
    const [vertex, fragment] = [params.vertexShader, params.fragmentShader].map(decodeURIComponent);
    const missing = [vertex, fragment].filter((f) => !exists(f));
    if (missing.length) {
        console.log(`Skipped ${name}: no ${missing.map((f) => path.basename(f)).join(' or ')}`);
        continue;
    }
    const uniforms = {}, textures = {};
    for (const [key, { value }] of Object.entries(params.uniforms)) {
        if (/^u_(SceneLight|ambient|fog|time)/.test(key)) continue;
        if (typeof value === 'string') {
            let image = decodeURIComponent(value);
            if (!exists(image)) {
                // Some are listed under an old name. The file is named after the setting.
                image = image.replace(/-[^-]+\.png$/, `-${key.slice(2)}.png`);
                console.log(`${name}: ${path.basename(value)} is missing, ${exists(image) ? `used ${path.basename(image)}` : 'left out'}`);
                if (!exists(image)) continue;
            }
            const settings = loaded.brushTextureSettings[name]?.[key] ?? {};
            textures[key] = { file: copy(image, 'textures'), wrap: settings.wrapU ?? 'repeat', filter: settings.filter ?? 'bilinear' };
        } else if (plain(value) !== undefined && value !== null) {
            uniforms[key] = plain(value);
        }
    }
    const state = loaded.getTiltBrushMaterialRenderState(name) ?? {
        doubleSided: (params.side ?? 0) === 2,
        blending: params.blending ?? 1,
        additive: params.blending === 2 || (params.blending === 5 && params.blendSrc === 201 && params.blendDst === 201)
    };
    brushes[name] = {
        guids: guids.filter((guid) => loader.lookupMaterialName(guid) === name),
        vertex: copy(vertex, 'shaders'),
        fragment: copy(fragment, 'shaders'),
        // 'add' multiplies by alpha first, 'add_one' doesn't
        blend: state.additive ? (params.blending === 2 ? 'add' : 'add_one') : (params.blending === 1 ? 'alpha' : 'opaque'),
        double_sided: state.doubleSided,
        uniforms,
        textures
    };
}
fs.writeFileSync(path.join(target, 'brushes.json'), `${JSON.stringify(brushes, null, 1)}\n`);
console.log(`${Object.keys(brushes).length} brushes, ${fs.readdirSync(path.join(target, 'textures')).length} textures`);
