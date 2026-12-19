"""More PHP files built by a review to make the fixer edit wrongly or lose a fix: loops, list assignments,
values already in the new shape, and wrappers in other files. See :mod:`test_php_review`."""

from __future__ import annotations

import pytest

from test_fixer import plan_for
from test_fixer_v2 import plan_v2
from test_php_fixer import outcome
from test_php_review import FC, H, L, O, PI, SUB

ANCHOR = f"{SUB}($id, ['billing_cycle_anchor' => $a]);\n"
NOT_EDITED = {
    "a list assignment first in the file": f"[$p, $o] = build();\nif (!$p) {{\n  $p = {L};\n}}\n{PI}($p);\n",
    "a list assignment after a block": f"$p = {L};\nif ($o) {{\n  log_it();\n}}\n[$p, $o] = build();\n{PI}($p);\n",
    "a list assignment after a condition": f"$p = {L};\nif ($o) [$p, $o] = build();\n{PI}($p);\n",
    "a list assignment after else": f"$p = {L};\nif ($o) log_it(); else [$p] = build();\n{PI}($p);\n",
    "+= in the body, the call in the while condition": f"$params = {L};\nwhile (($intent = {PI}($params))->status !== 'succeeded') {{\n  $params += fallback_params($intent);\n}}\n",
    "[$k] = in the body, the call in the while condition": f"$p = {L};\nwhile ($r = {PI}($p)) {{\n  $p[$r->k] = $r->v;\n}}\n",
    "if/else as a loop's body, else rebinds": f"$p = {L};\nforeach ($xs as $x)\n  if ($x->due)\n    {PI}($p);\n  else\n    $p = build($x);\n",
    "if/else as a loop's body, else writes": f"$p = {L};\nforeach ($opts as $k => $v)\n  if ($k === 'go') {PI}($p);\n  else $p[$k] = $v;\n",
    "if/else as a loop's body, else extracts": f"$p = {L};\nwhile ($x = nxt())\n  if ($x->due) {PI}($p); else extract($x);\n",
    "if/else as the body of do": f"$p = {L};\ndo\n  if ($x->due) {PI}($p); else $p = build($x);\nwhile ($x = nxt());\n",
    "if/elseif/else block as a loop's body": f"$p = {L};\nforeach ($xs as $x)\n  if ($x->due) {PI}($p);\n  elseif ($x->a) log_it();\n  else {{ $p = build($x); }}\n",
    "try/catch as a loop's body": f"$p = {L};\nforeach ($xs as $x)\n  try {{ {PI}($p); }} catch (\\Exception $e) {{ $p = build($x); }}\n",
    "a rebinding on a condition hides no later write": f"function f($xs) {{\n  $p = {L};\n  foreach ($xs as $x) {{\n    if ($x->reset) {{\n      $p = {L};\n    }}\n    {PI}($p);\n    $p += $x->extra;\n  }}\n}}\n",
    "an include earlier in the loop": f"function f($os) {{\n  foreach ($os as $o) {{\n    include 'row.php';\n    $p = {L};\n    {PI}($p);\n  }}\n}}\n",
    "a comment for PHP 7 before a wrapper's caller": f"function acme_charge(array $params) {{\n  return {PI}($params);\n}}\n#[old] acme_charge({L});\n",
    "a short tag's comment around a wrapper's caller": f"function acme_charge(array $params) {{\n  return {PI}($params);\n}}\nfunction a() {{ ?><? /* ?><?php }}\nfunction pay() {{ return acme_charge({L}); }}\n/* */\n",
    "an apostrophe in a PHP 7 comment": f"$p = {L};\n#[note] don't send the default\n$p = build(); # it's set\n{PI}($p);\n",
    "global without a space": f"$p = {L};\n{PI}($p);\nfunction g() {{ global$p; return send($p); }}\n",
}
VALUES = {
    "a list assignment after the open tag": f"$a = 'now';\n?>\n<h1>Plan</h1>\n<?php\n[$id, $a] = resolve_anchor($_GET);\n{ANCHOR}",
    "a list assignment after else": f"$a = 'now';\nif ($x) foo();\nelse [$id, $a] = [1, ['type' => 'now']];\n{ANCHOR}",
    "else of a loop's body": f"$a = 'now';\nforeach ($ids as $id)\n  if ($id) {ANCHOR}  else $a = ['type' => 'unchanged'];\n",
    "match": f"$a = match ($w) {{ 'x' => ['type' => 'now'], default => ['type' => 'unchanged'] }};\n{ANCHOR}",
    "an alias": f"$b = ['type' => 'now'];\n$a = $b;\n{ANCHOR}",
    "a chained assignment": f"$a = $b = ['type' => 'now'];\n{ANCHOR}",
    "a function of the file": f"function anchor() {{ return ['type' => 'now']; }}\n$a = anchor();\n{ANCHOR}",
    "a function of the file by its type": f"function anchor(): array {{ return load(); }}\n$a = anchor();\n{ANCHOR}",
    "array_filter": f"$a = array_filter(['type' => $t]);\n{ANCHOR}",
    "a union of arrays": f"$a = $base + ['type' => 'now'];\n{ANCHOR}",
    "an arrow function's typed parameter": f"$f = fn(array $a, $id) => {ANCHOR}",
    "an arrow function's default": f"$f = fn($id, $a = ['type' => 'now']) => {ANCHOR}",
    "an arrow function's string": f"$f = fn(string $c) => {FC}(['filters' => ['countries' => $c]]);\n",
    "a typed property": f"class A {{\n  private array $a = ['type' => 'now'];\n  function f($id) {{ return {SUB}($id, ['billing_cycle_anchor' => $this->a]); }}\n}}\n",
    "an untyped property with a default": f"class A {{\n  public $a = ['type' => 'now'];\n  function f($id) {{ return {SUB}($id, ['billing_cycle_anchor' => $this->a]); }}\n}}\n",
    "a promoted constructor parameter": f"class A {{\n  function __construct(private array $a) {{}}\n  function f($id) {{ return {SUB}($id, ['billing_cycle_anchor' => $this->a]); }}\n}}\n",
    "a property set elsewhere": f"class A {{\n  function g() {{ $this->a = ['type' => 'now']; }}\n  function f($id) {{ return {SUB}($id, ['billing_cycle_anchor' => $this->a]); }}\n}}\n",
    "two variables set from each other": f"while ($x) {{ $a = $b; $b = $a; }}\n{ANCHOR}",
}
VALUES_EDITED = {
    "a parameter": f"function g($id, $a) {{ {ANCHOR}}}\n",
    "a string parameter": f"function g($id, string $a) {{ {ANCHOR}}}\n",
    "an alias of a string": f"$b = 'now';\n$a = $b;\n{ANCHOR}",
    "a typed string property": f"class A {{\n  private string $a = 'now';\n  function f($id) {{ return {SUB}($id, ['billing_cycle_anchor' => $this->a]); }}\n}}\n",
    "an arrow function's string": f"$f = fn($id, string $a) => {ANCHOR}",
    "a function that returns a string": f"function anchor() {{ return 'now'; }}\n$a = anchor();\n{ANCHOR}",
    "1500 brackets": "$a = " + "(" * 1500 + "'now'" + ")" * 1500 + f";\n{ANCHOR}",
}
EDITED = {
    "the call in a foreach head": f"$params = {L};\nforeach ({PI}($params)->charges->data as $charge) {{\n    $params = ['charge' => $charge->id];\n    $refund = \\Stripe\\Refund::create($params);\n}}\n",
    "the call in the first part of a for": f"$p = {L};\nfor ($i = {PI}($p); $i; $i = nxt($i)) {{\n  $p = null;\n}}\n",
    "a loop without braces before the call": f"function f($rows) {{\n  foreach ($rows as $r)\n    if ($r->ok) {{\n      $n++;\n    }}\n  if ($n) {{\n    $p = {L};\n    {PI}($p);\n    $p = null;\n  }}\n}}\n",
    "a rebinding after a loop without braces": f"$p = {L};\nforeach ($orders as $o)\n  if ($o->due) {{\n    {PI}($p);\n  }}\n$p = null;\n",
    "a group import with a comma at its end": f"namespace App;\nuse App\\Services\\Stripe;\nuse Stripe\\{{\n  PaymentIntent,\n  Refund,\n}};\nPaymentIntent::create({L});\n",
    "Redis::eval after the call": f"$p = {L};\n{PI}($p);\nRedis::eval($lua, 1);\n$redis->eval($lua, 1);\n",
    "a JavaScript template in a single-quoted string": f"$p = {L};\n{PI}($p);\necho '<script>show(`${{res.error}}`)</script>'; // ${{a.b}}\n",
    "a JavaScript template in the page": f"$p = {L};\n{PI}($p);\n?>\n<script>show(`${{res.error}}`)</script>\n",
    "$GLOBALS in a comment and by another key": f"$p = {L};\n{PI}($p);\nfunction g() {{ return $GLOBALS['my-key']; }} // $GLOBALS\n",
    "a template tag in an earlier function": f"function t() {{ ?><p class=\"x\">it's <%= name %></p><?php }}\nfunction pay() {{ return {PI}({L}); }}\n",
    "a comment that names __halt_compiler": f"foo // __halt_compiler \n ();\n{PI}({L});\n",
    "an array element assigned after a block": f"$p = {L};\nif ($o) {{ log_it(); }}\n$o[$p2] = 1;\n{PI}($p);\n",
}
GATEWAY = f"<?php\nfunction acme_charge(array $params) {{\n    $i = {PI}($params);\n    %s\n    return $i;\n}}\n"
CALLER = f"<?php\nfunction pay() {{ return acme_charge({L}); }}\n"
EXPOSES = {"require_once __DIR__ . '/Receipt.php';", "include 'done.php';", "Log::debug('x', func_get_args());"}
HARMLESS = {"// posts to /v1/${i.id}", "$js = 'u/${a.b}';", "$redis->eval('x', 1);"}


def across(tmp_path, line):
    return plan_for(tmp_path, {"inc/gateway.php": GATEWAY % line, "inc/ctl.php": CALLER, "composer.json": '{"name":"a/b","type":"project"}'})


@pytest.mark.parametrize("label", sorted(NOT_EDITED))
def test_nothing_is_edited(tmp_path, label):
    plan = plan_for(tmp_path, {"pay.php": H + NOT_EDITED[label]})
    assert not plan.fixes and (plan.unfixable or plan.not_attempted)


@pytest.mark.parametrize("label", sorted(VALUES))
def test_a_value_that_may_not_have_the_old_shape_is_not_rewritten(tmp_path, label):
    plan = plan_v2(tmp_path, {"pay.php": H + VALUES[label]})
    assert not plan.fixes and (plan.unfixable or plan.not_attempted)


@pytest.mark.parametrize("label", sorted(VALUES_EDITED))
def test_a_value_of_the_old_shape_is_still_rewritten(tmp_path, label):
    plan = plan_v2(tmp_path, {"pay.php": H + VALUES_EDITED[label]})
    assert len(plan.fixes) == 1 and "['type' => $" in plan.fixes[0].content


@pytest.mark.parametrize("label", sorted(EDITED))
def test_these_are_still_fixed(tmp_path, label):
    assert outcome(tmp_path, H + EDITED[label]) == ("fixed", (H + EDITED[label]).replace(O, "allowed_" + O))


@pytest.mark.parametrize("line", sorted(EXPOSES))
def test_a_caller_of_a_wrapper_that_exposes_its_parameter_is_reported_not_edited(tmp_path, line):
    plan = across(tmp_path, line)
    assert not plan.fixes and [u.file for u in plan.unfixable] == ["inc/ctl.php"]


@pytest.mark.parametrize("line", sorted(HARMLESS))
def test_a_caller_of_a_wrapper_that_exposes_nothing_is_fixed(tmp_path, line):
    assert [f.file for f in across(tmp_path, line).fixes] == ["inc/ctl.php"]


def test_an_import_in_a_short_tag_before_the_function(tmp_path):
    src = f"<? use App\\Stripe; ?>\n<?php function pay() {{ return Stripe\\PaymentIntent::create({L}); }}\n"
    assert not plan_for(tmp_path, {"pay.php": src}).fixes


def test_an_xml_declaration_with_php_inside(tmp_path):
    src = f"<?xml version=\"1.0\" encoding=\"<?php echo 'x'; ?>\"?>\n<?php {PI}({L});\n"
    assert outcome(tmp_path, src)[0] == "fixed"


def test_a_wrapper_that_logs_another_key(tmp_path):
    src = H + f"function w($params) {{\n  error_log(\"charged {{$params['amount']}}\");\n  return {PI}($params);\n}}\nfunction go() {{ return w({L}); }}\n"
    plan = plan_for(tmp_path, {"pay.php": src})
    assert not plan.unfixable and [f.content for f in plan.fixes] == [src.replace(O, "allowed_" + O)]
