"""Candidate facets preserve exact recorded identities and canonical run data."""
import subprocess
from pathlib import Path


def test_run_facets():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const b = require('./site/comparison-browsing.js');
const a = {id:'a', model_id:'m', recipe_id:'same', tested:{
  accelerator_key:'gpu-x8', hardware_profile:'profile-a', hardware_profile_revision:1,
  platform:{stack:'rhoai', version:'3.6'}}};
const otherProfile = {...a, id:'b', tested:{...a.tested, hardware_profile:'profile-b', hardware_profile_revision:2}};
const otherModel = {...a, id:'c', model_id:'other'};
const otherStack = {...a, id:'d', tested:{...a.tested, platform:{stack:'vllm', version:'3.6'}}};
const unknown = {id:'u', tested:{}};
const runs = [a, otherProfile, otherModel, otherStack, unknown];
const before = JSON.stringify(runs);
assert.equal(b.options(runs, 'hardware').length, 2);
assert.equal(b.options(runs, 'platform').length, 3);
assert.equal(b.options(runs, 'recipe').length, 3);
assert(b.matches(unknown, {hardware:b.fact(unknown, 'hardware').value}));
assert(!b.matches(a, {platform:b.fact(otherStack, 'platform').value}));
assert(!b.matches(otherModel, {recipe:b.fact(a, 'recipe').value}));
const filters = {model:b.fact(a, 'model').value, hardware:b.fact(a,'hardware').value,
 platform:b.fact(a,'platform').value, recipe:b.fact(a,'recipe').value};
assert.deepEqual(runs.filter(r => b.matches(r,filters)).map(r=>r.id), ['a','b']);
assert.equal(runs.filter(r => b.matches(r,{...filters,model:b.fact(otherModel,'model').value})).length,0);
assert.equal(runs.filter(r => b.matches(r,{})).length,5);
assert.equal(JSON.stringify(runs), before);
assert.deepEqual(b.options([...runs].reverse(),'platform'), b.options(runs,'platform'));
"""], cwd=Path(__file__).resolve().parents[1], check=True)
