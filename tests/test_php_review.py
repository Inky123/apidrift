"""PHP files a review of the fixer built to make it edit wrongly, lose a fix, or run slowly. The expected
outcomes follow PHP's own scanner and grammar."""

from __future__ import annotations

import time

import pytest

from test_fixer import plan_for
from test_fixer_v2 import plan_v2
from test_php_fixer import outcome

H, O = "<?php\n", "payment_method_types"
PI, SUB = "\\Stripe\\PaymentIntent::create", "\\Stripe\\Subscription::update"
FC = "\\Stripe\\FinancialConnections\\Session::create"
L = f"['{O}' => ['card']]"
GAP = "?>\n<b>x</b>\n<?php\n"

NOT_EDITED = {
    # ``Enum`` as a class name is not the keyword
    "Enum parameter, array also sent elsewhere": f"function f(Enum $o) {{\n  if ($o) {{\n    $p = {L};\n    {PI}($p);\n  }}\n  return send($p);\n}}\n",
    "Enum return type": f"function f($o): Enum {{\n  if ($o) {{\n    $p = {L};\n    {PI}($p);\n  }}\n  return send($p);\n}}\n",
    "Enum::cases()": f"foreach (Enum::cases() as $c) {{\n  if ($c) {{ $p = {L}; {PI}($p); }}\n  send($p);\n}}\n",
    "Laravel's Enum rule": f"use Illuminate\\Validation\\Rules\\Enum;\nclass PayController {{\n  public function pay($request, $stripe) {{\n    if ($request->validate(['c' => [new Enum(Currency::class)]])) {{\n      if ($request->now) {{\n        $params = {L};\n        $stripe->paymentIntents->create($params);\n      }}\n      Log::info('sent', $params);\n    }}\n  }}\n}}\n",
    "Enum parameter, rebound": f"function f(Enum $o) {{\n  if ($o) {{\n    $p = {L};\n  }}\n  $p = other($o);\n  if ($o) {{\n    {PI}($p);\n  }}\n}}\n",
    "Enum in a wrapper that logs its parameter": f"function charge(Enum $e, $params) {{\n  log_request($params);\n  if ($e) {{ return {PI}($params); }}\n}}\nfunction go($e) {{ return charge($e, {L}); }}\n",
    # data after __halt_compiler
    "__halt_compiler with a comment before its brackets": f"echo 1;\n__halt_compiler /* data */ ();\n{PI}({L});\n",
    "__halt_compiler with a comment before its semicolon": f"echo 1;\n__halt_compiler() # end\n;\n{PI}({L});\n",
    # imports in any case
    "an alias in another case": f"use App\\Billing as stripe;\nStripe\\PaymentIntent::create({L});\n",
    "an alias in another case, across HTML": f"use App\\Billing as stripe;\n{GAP}Stripe\\PaymentIntent::create({L});\n",
    "one name imported in two namespaces": f"namespace A {{ use App\\Models\\PaymentIntent; PaymentIntent::create(['x'=>1]); }}\nnamespace B {{ use Stripe\\PaymentIntent; PaymentIntent::create({L}); }}\n",
    # loops are whole statements
    "the call in a while condition": f"$p = {L};\nwhile ($r = {PI}($p)) {{\n  $p = nxt($r);\n}}\n",
    "the call in a while condition, across HTML": f"$p = {L};\nwhile ($r = {PI}($p)) {{ ?>\n<li>x</li>\n<?php $p = nxt($r); }}\n",
    "extract() in the body of that loop": f"$p = {L};\nwhile ($r = {PI}($p)) {{\n  extract($r);\n}}\n",
    "a loop body without braces": f"$p = {L};\nwhile ($r = {PI}($p))\n  $p = nxt($r);\n",
    "one statement that calls, then extracts": f"$p = {L};\nforeach ($o as $x) {PI}($p) and extract($x);\n",
    "do ... while": f"$p = {L};\ndo {{ }} while ({PI}($p) && ($p = nxt()));\n",
    "extract() later in the loop that binds it on a condition": f"foreach ($o as $x) {{ if ($x) {{ $p = {L}; }} {PI}($p); extract($x); }}\n",
    # a wrapper's parameter used without its name
    "a view included by the wrapper": f"function w($params) {{\n  $i = {PI}($params);\n  include 'view.php';\n  return $i;\n}}\nfunction go() {{ return w({L}); }}\n",
    "func_get_args() in the wrapper": f"function w($params) {{\n  audit(func_get_args());\n  return {PI}($params);\n}}\nfunction go() {{ return w({L}); }}\n",
    "func_get_args() after the parameter is overwritten": f"function f($p) {{\n  $p = {L};\n  {PI}($p);\n  audit(func_get_args());\n}}\n",
    "$$n in the wrapper": f"function w($params, $n) {{\n  $i = {PI}($params);\n  audit($$n);\n  return $i;\n}}\nfunction go() {{ return w({L}, 'x'); }}\n",
    "the parameter in a string of the wrapper": f"function w($params) {{\n  audit(\"{{$this->json($params)}}\");\n  return {PI}($params);\n}}\nfunction go() {{ return w({L}); }}\n",
    # reads inside strings
    "$GLOBALS in a string": f"$p = {L};\n{PI}($p);\nfunction g() {{ return \"{{$GLOBALS['j']($GLOBALS['p'])}}\"; }}\n",
    "${$n} in a string": f"$p = {L};\n{PI}($p);\n$n='p'; send(\"{{${{$n}}['x']}}\");\n",
    # files read differently by version or setting
    "a heredoc with lone carriage returns": f"$d = <<<'EOT'\r{PI}({L});\rEOT;\r",
    "a heredoc label with an accent": f"$d = <<<É\n{PI}({L});\nÉ;\n",
    "#[ is a comment for PHP 7": f"#[old] {PI}({L});\n",
}
VALUES = {
    "wrap_type: an Enum parameter before the body": f"function g(Enum $e, $id) {{\n  $a = ['type' => 'now'];\n  if ($e) {{ {SUB}($id, ['billing_cycle_anchor' => $a]); }}\n}}\n",
    "rename_first: an Enum parameter before the body": f"function g(Enum $e) {{\n  $c = 'US';\n  {FC}(['filters' => ['countries' => $c]]);\n}}\n",
    "foreach over new shapes": f"foreach ([['type' => 'now']] as $a) {{ ?><b>x</b><?php {SUB}($id, ['billing_cycle_anchor' => $a]); }}\n",
    "a key written into it": f"$a['type'] = 'now';\n{GAP}{SUB}($id, ['billing_cycle_anchor' => $a]);\n",
    "imported by a closure": f"$a = ['type' => 'now'];\n$g = function () use ($a, $id) {{ ?><b>x</b><?php {SUB}($id, ['billing_cycle_anchor' => $a]); }};\n",
    "either of two strings": f"function g($x) {{\n  $c = $x ? 'US' : 'CA';\n  ?><b>x</b><?php\n  return {FC}(['filters' => ['countries' => $c]]);\n}}\n",
    "global": f"function g($id) {{ global $a; {SUB}($id, ['billing_cycle_anchor' => $a]); }}\n",
    "an array parameter": f"function g($id, array $a) {{ {SUB}($id, ['billing_cycle_anchor' => $a]); }}\n",
    "a default in the new shape": f"function g($id, $a = ['type' => 'now']) {{ {SUB}($id, ['billing_cycle_anchor' => $a]); }}\n",
    "a string parameter": f"function g(string $c) {{ {FC}(['filters' => ['countries' => $c]]); }}\n",
    "a string default": f"function g($c = 'US') {{ {FC}(['filters' => ['countries' => $c]]); }}\n",
    "a bracketed string": f"$c = ('US');\n{FC}(['filters' => ['countries' => $c]]);\n",
    "a cast to string": f"$c = (string) $x;\n{FC}(['filters' => ['countries' => $c]]);\n",
}
EDITED = {
    "MyCLabs Enum parameter": f"use MyCLabs\\Enum\\Enum;\nclass Pay {{\n  public function pay(Enum $currency, $stripe) {{\n    $params = {L};\n    return $stripe->paymentIntents->create($params);\n  }}\n}}\n",
    "Enum::tryFrom in a condition": f"function f($o) {{\n  if (Enum::tryFrom($o)) {{\n    $p = {L};\n    return {PI}($p);\n  }}\n}}\n",
    "instanceof Enum": f"function f($o) {{\n  if ($o instanceof Enum) {{\n    $p = {L};\n    return {PI}($p);\n  }}\n}}\n",
    "a constant named ENUM": f"function f($o) {{\n  if ($o === ENUM) {{\n    $p = {L};\n    return {PI}($p);\n  }}\n}}\n",
    "a real enum in the file": f"enum Suit: string {{ case A = 'a'; public function f() {{ $p = {L}; return {PI}($p); }} }}\n",
    "a function whose name ends in __halt_compiler": f"my__halt_compiler();\n{PI}({L});\n",
    "a method named __halt_compiler": f"$o->__halt_compiler();\n{PI}({L});\n",
    "a variable named __halt_compiler": f"$__halt_compiler();\n{PI}({L});\n",
    "doubled carriage returns": f"// pay\r\r\n{PI}({L});\r\r\n",
    "a comment ended by a carriage return at the end": f"{PI}({L});\n// x\r",
    "a property named like a keyword": f"$p = {L};\n$i = {PI}($p);\n$require = $i->id;\n$i->include = 1;\n",
    "a trait named Stripe": f"namespace App;\nuse App\\Concerns\\Stripe;\nclass Pay {{\n  use Stripe;\n  function f() {{ return {PI}({L}); }}\n}}\n",
    "a trait with the name of an import": f"use Stripe\\PaymentIntent;\nclass Pay {{\n  use \\App\\Concerns\\PaymentIntent;\n  function f() {{ return PaymentIntent::create({L}); }}\n}}\n",
    "an import in a braced namespace": f"namespace App {{\n  use Stripe\\PaymentIntent;\n  PaymentIntent::create({L});\n}}\n",
    "an import in the braced global namespace": f"namespace {{\n  use Stripe\\PaymentIntent;\n  PaymentIntent::create({L});\n}}\n",
    "func_get_args() beside a variable that is no parameter": f"function f($o) {{\n  $p = {L};\n  {PI}($p);\n  audit(func_get_args());\n}}\n",
    "another entry of $GLOBALS": f"$p = {L};\n{PI}($p);\nfunction db() {{ return $GLOBALS['db']; }}\n",
}


@pytest.mark.parametrize("label", sorted(NOT_EDITED))
def test_nothing_is_edited(tmp_path, label):
    assert not plan_for(tmp_path, {"pay.php": H + NOT_EDITED[label]}).fixes


@pytest.mark.parametrize("label", sorted(VALUES))
def test_a_value_that_may_not_have_the_old_shape_is_not_rewritten(tmp_path, label):
    plan = plan_v2(tmp_path, {"pay.php": H + VALUES[label]})
    assert not plan.fixes and (plan.unfixable or plan.not_attempted)  # reported, and left to a person


@pytest.mark.parametrize("label", sorted(EDITED))
def test_these_are_still_fixed(tmp_path, label):
    status, text = outcome(tmp_path, H + EDITED[label])
    assert (status, text) == ("fixed", (H + EDITED[label]).replace(O, "allowed_" + O))


def test_a_call_behind_a_twice_imported_name_is_reported_though_not_edited(tmp_path):
    plan = plan_for(tmp_path, {"pay.php": H + NOT_EDITED["one name imported in two namespaces"]})
    assert not plan.fixes and (plan.unfixable or plan.not_attempted)


SLOW = {
    "<script": ("?>\n", "<script "),
    "global": ("", "global "),
    "comments ended by a carriage return": ("", "//\r"),
    "comments ended by a closing tag": ("", "//?><?php "),
    "enum": ("", "ENUM "),
    "nested loops": ("", "while ($a) "),
    "__halt_compiler": ("", "__halt_compiler "),
}


@pytest.mark.parametrize("label", sorted(SLOW))
def test_time_grows_with_the_file_not_its_square(tmp_path, label):
    before, piece = SLOW[label]

    def seconds(size: int) -> float:
        start = time.process_time()
        outcome(tmp_path, f"{H}$p = {L};\n{PI}($p);\n{before}" + piece * (size // len(piece)))
        return time.process_time() - start

    seconds(1000)
    assert seconds(400_000) < 8 * seconds(100_000) + 0.5
