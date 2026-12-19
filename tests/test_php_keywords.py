"""PHP reads its keywords and function names in any letter case, stops at ``__halt_compiler();``, ends a ``//``
comment at a lone carriage return, and shares variables with included files and ``global``. Each case here
was once edited as if it did not.
"""

import pytest

from test_fixer import NEW, OLD
from test_php_fixer import H, K, PI, outcome

L = f"['{OLD}' => ['card']]"


def body(code: str, args: str = "$o") -> str:
    return H + f"function f({args}) {{\n{code}}}\n"


NEVER_FIXED = {
    "EXTRACT between the array and the call": body(f"  $p = {L};\n  EXTRACT($o);\n  return {PI}($p);\n"),
    "Include between them": body(f"  $p = {L};\n  Include 'x.php';\n  return {PI}($p);\n"),
    "EVAL between them": body(f"  $p = {L};\n  EVAL($o);\n  return {PI}($p);\n"),
    "a GLOBAL array": body(f"  GLOBAL $p;\n  $p = {L};\n  g();\n  return {PI}($p);\n"),
    "Compact after the call": body(f"  $p = {L};\n  $i = {PI}($p);\n  return Compact('p', 'i');\n"),
    "IF: ... ENDIF around a second array": body(f"  $p = {L};\n  IF ($o):\n    $p = {L};\n  ENDIF;\n  return {PI}($p);\n"),
    "FOREACH: ... ENDFOREACH with a later assignment":
        body(f"  $p = {L};\n  FOREACH ($o as $x):\n    {PI}($p);\n    $p = $x;\n  ENDFOREACH;\n"),
    "a Function() closure's own variable": body(f"  $p = ['amount' => 1];\n  $h = Function() {{ $p = {L}; }};\n  return {PI}($p);\n"),
    "Namespace makes the class another one": H + f"Namespace App;\nStripe\\PaymentIntent::create({L});\n",
    "USE ... AS makes the class another one": H + f"USE App\\Billing AS Stripe;\nStripe\\PaymentIntent::create({L});\n",
    "one name imported twice, in two namespaces": H + (
        f"namespace A {{ use App\\Models\\PaymentIntent; PaymentIntent::create({L}); }}\nnamespace B {{ use Stripe\\PaymentIntent; }}\n"),
    "extract() later in the loop": body(f"  $p = {L};\n  foreach ($o as $x) {{\n    {PI}($p);\n    extract($x);\n  }}\n"),
    "an include later in the loop": body(f"  $p = {L};\n  foreach ($o as $x) {{\n    {PI}($p);\n    include 'row.php';\n  }}\n"),
    "goto back to the call": H + f"$p = {L};\nagain:\n{PI}($p);\n$p = nxt();\nif ($p) goto again;\n",
    "a view included after the call sees the array": body(f"  $p = {L};\n  $i = {PI}($p);\n  include 'view.php';\n"),
    "a function reads the array as a global": H + f"$p = {L};\n{PI}($p);\nfunction g() {{ global $a, $p; return send($p); }}\n",
    "a function reads the array through $GLOBALS": H + f"$p = {L};\n{PI}($p);\nfunction g() {{ return send($GLOBALS['p']); }}\n",
    "a carriage return ends the comment before another use": H + f"$p = {L};\n{PI}($p); // first\rsend($p);\n",
    "a carriage return ends the comment before an assignment": H + f"$p = {L};\n// reset\r$p = other();\n{PI}($p);\n",
    "data after __halt_compiler": H + f"echo 1;\n__halt_compiler();\n{PI}({L});\n",
    "a function in the data after __halt_compiler": H + f"echo 1;\n__HALT_COMPILER ( ) ;\nfunction f() {{ return {PI}({L}); }}\n",
    "tags in the data after __halt_compiler": H + f"echo 1;\n__halt_compiler() ?>\n<?php {PI}({L});\n",
    "a heredoc line that starts with the marker and a curly quote":
        H + f"$doc = <<<EOT\n  EOT\u2019s example:\n  function f() {{ return {PI}({L}); }}\n  EOT;\necho $doc;\n",
}


@pytest.mark.parametrize("label", sorted(NEVER_FIXED))
def test_nothing_is_edited(tmp_path, label):
    kind, _ = outcome(tmp_path, NEVER_FIXED[label])
    assert kind != "fixed"


STILL_FIXED = {
    "code before __halt_compiler": f"{PI}(['{K}' => ['card']]);\n__halt_compiler();\n'{OLD}' => <? ( [ data",
    "__halt_compiler named in a string and a comment": f"$s = '__halt_compiler();'; // __halt_compiler();\n{PI}(['{K}' => ['card']]);\n",
    "an include inside another function, after the call":
        f"$p = ['{K}' => ['card']];\n{PI}($p);\nfunction g() {{ include 'x.php'; }}\n",
    "an include in a loop the call is not in":
        f"function f($o) {{\n  foreach ($o as $x) {{ include 'x.php'; }}\n  $p = ['{K}' => ['card']];\n  return {PI}($p);\n}}\n",
    "another variable declared global": f"$p = ['{K}' => ['card']];\n{PI}($p);\nfunction g() {{ global $pay; return $pay; }}\n",
    "the same import written twice": f"use Stripe\\PaymentIntent;\nuse Stripe\\PaymentIntent;\nPaymentIntent::create(['{K}' => ['card']]);\n",
    "a comment with Windows line ends": f"// pay\r\n{PI}(['{K}' => ['card']]); // done\r\n",
}


@pytest.mark.parametrize("label", sorted(STILL_FIXED))
def test_what_these_rules_do_not_touch_is_still_fixed(tmp_path, label):
    template = H + STILL_FIXED[label]
    assert outcome(tmp_path, template.replace(K, OLD)) == ("fixed", template.replace(K, NEW))
