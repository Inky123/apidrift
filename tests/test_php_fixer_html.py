"""PHP fixes in files that mix PHP and HTML (``?> ... <?php``): what is let through, and what still is not.

HTML cannot change a variable, so the only thing it can spoil is the reading. Two shapes are fixed, both
only when every tag in the file is one PHP reads the same way under every setting: an array literal written
at the call, with HTML anywhere outside the call, and a variable whose assignments and call all come before
the first HTML of the function. Everything else here must end in a refusal or in "not attempted".
"""

import pytest

from apidrift import phplex
from test_fixer import NEW, OLD, plan_for
from test_fixer_v2 import plan_v2
from test_php_fixer import H, K, PI, outcome

PAGE = "<!DOCTYPE html>\n<html>\n  <head><script src=\"https://js.stripe.com/v3/\"></script></head>\n  <body>\n"
SECRET = "    <script>confirm('<?= $intent->client_secret; ?>')</script>\n  </body>\n</html>\n"

# --- fixed ----------------------------------------------------------------------------

FIXED = {
    "Stripe's own sample: HTML in the catch block and a page after the code": (
        "require_once 'shared.php';\n\ntry {\n"
        f"  $intent = $stripe->paymentIntents->create([\n    '{K}' => ['card'],\n    'amount' => 1999,\n  ]);\n"
        "} catch (\\Stripe\\Exception\\ApiErrorException $e) {\n  http_response_code(400);\n?>\n  <h1>Error</h1>\n<?php\n  exit;\n}\n?>\n\n"
        + PAGE + SECRET
    ),
    "a page that ends in HTML with no closing tag of its own": f"$intent = {PI}(['{K}' => ['card']]);\n?>\n{PAGE}  </body>\n</html>\n",
    "HTML before the call, parameters written at the call":
        f"$title = 'Pay';\n?>\n{PAGE}<?php\n$intent = {PI}(['amount' => 1, '{K}' => ['card']]);\n?>\n{SECRET}",
    "a function that prints HTML after its call":
        f"function pay() {{\n  $intent = {PI}(['{K}' => ['card']]);\n  ?><p>Thanks</p><?php\n  return $intent;\n}}\n",
    "a function that prints HTML before its call":
        f"function pay() {{\n  ?><p>One moment</p><?php\n  return {PI}(['{K}' => ['card']]);\n}}\n",
    "the call inside an echo tag": f"?>\n<p data-secret=\"<?= {PI}(['{K}' => ['card']])->client_secret ?>\"></p>\n",
    "a variable assigned and sent before the page starts":
        f"$p = ['amount' => 1, '{K}' => ['card']];\n$intent = {PI}($p);\n?>\n{PAGE}{SECRET}",
    "a variable, with HTML after the call in the same function":
        f"function pay() {{\n  $p = ['{K}' => ['card']];\n  $intent = {PI}($p);\n  ?><p>Thanks</p><?php\n  return $intent;\n}}\n",
    "another key of the variable is printed in the page":
        f"$p = ['amount' => 1, '{K}' => ['card']];\n{PI}($p);\n?>\n<p><?= $p['amount'] ?></p>\n",
    "the old name in the page's own text is left alone":
        f"{PI}(['{K}' => ['card']]);\n?>\n<p>We send '{OLD}' => ['card'] to Stripe.</p>\n<input name=\"{OLD}[]\">\n",
    "the variable's name in the page's text is not a use of it":
        f"$p = ['{K}' => ['card']];\n{PI}($p);\n?>\n<p>Set $p and {{$p['{OLD}']}} in config.php</p>\n",
    "an upper-case tag and a tab after it": f"{PI}(['{K}' => ['card']]);\n?>\n<b>x</b>\n<?PHP\techo 1;\n",
    "a file that reopens PHP at its very end": f"{PI}(['{K}' => ['card']]);\n?>\n<b>x</b>\n<?php",
    "a closing tag that ends a line comment": f"{PI}(['{K}' => ['card']]); // done ?>\n<b>x</b>\n<?php echo 1;\n",
}


@pytest.mark.parametrize("label", sorted(FIXED))
def test_the_key_is_renamed_and_the_html_is_untouched(tmp_path, label):
    template = H + FIXED[label]
    assert outcome(tmp_path, template.replace(K, OLD)) == ("fixed", template.replace(K, NEW))


ELSEWHERE = {  # tags PHP may or may not run, where they cannot reach the call
    "an XML declaration (a syntax error when short tags are on)": f"<?xml version=\"1.0\"?>\n<?php {PI}(['{K}' => ['card']]);\n",
    "a short tag in another function":
        H + f"function page() {{\n  ?><? $x = 1; ?><?php\n}}\nfunction f() {{\n  return {PI}(['{K}' => ['card']]);\n}}\n",
    "a browser template in the page, the call in a function":
        H + f"function f() {{\n  return {PI}(['{K}' => ['card']]);\n}}\n?>\n<script type=\"text/template\"><li><%= name %></li></script>\n",
}


@pytest.mark.parametrize("label", sorted(ELSEWHERE))
def test_an_uncertain_tag_that_cannot_reach_the_call_changes_nothing(tmp_path, label):
    assert outcome(tmp_path, ELSEWHERE[label].replace(K, OLD)) == ("fixed", ELSEWHERE[label].replace(K, NEW))


def test_a_short_tag_inside_a_wrapper_stops_its_callers(tmp_path):
    src = H + (f"function charge_it($params) {{\n  ?><? $params['{OLD}'] = ['link']; ?><?php\n  return {PI}($params);\n}}\n"
               f"function go() {{\n  return charge_it(['{OLD}' => ['card']]);\n}}\n")
    plan = plan_for(tmp_path, {"a.php": src})
    assert plan.fixes == [] and [u.why for u in plan.unfixable] == ["unbounded"]


# --- ``?>`` ends a statement: nothing before it is read together with what follows ------------

CALLS_OTHER_CODE = {
    "a namespace ended by the tag": f"<?php namespace App ?>\n<?php\nStripe\\PaymentIntent::create(['{OLD}' => ['card']]);\n",
    "a namespace ended by the tag, the call in a function":
        f"<?php namespace App ?>\n<?php\nfunction f() {{ return Stripe\\PaymentIntent::create(['{OLD}' => ['card']]); }}\n",
    "an import ended by the tag": f"<?php use App\\Billing\\Stripe ?>\n<?php\nStripe\\PaymentIntent::create(['{OLD}' => ['card']]);\n",
    "an import alias ended by the tag":
        f"<?php use App\\Billing as Stripe ?>\n<p>hi</p>\n<?php Stripe\\PaymentIntent::create(['{OLD}' => ['card']]);\n",
    "a class name before the tag and a variable after it are not a typed parameter":
        f"<?php\n$ok = $a instanceof \\Stripe\\StripeClient ?>\n<b>x</b>\n<?php $shop->paymentIntents->create(['{OLD}' => ['card']]);\n",
}


@pytest.mark.parametrize("label", sorted(CALLS_OTHER_CODE))
def test_code_on_either_side_of_the_html_is_not_joined(tmp_path, label):
    assert outcome(tmp_path, CALLS_OTHER_CODE[label]) == ("nothing", None)


def test_an_import_ended_by_the_tag_is_read(tmp_path):
    src = f"<?php use Stripe\\PaymentIntent ?>\n<b>x</b>\n<?php PaymentIntent::create(['{OLD}' => ['card']]);\n"
    assert outcome(tmp_path, src) == ("fixed", src.replace(OLD, NEW))


# --- value rewrites: the value is a variable assigned on the other side of the HTML ------------

FC = "\\Stripe\\FinancialConnections\\Session::create"
SUB = "\\Stripe\\Subscription::update"
VALUES = {
    "a string assigned inside if/endif": f"$c = ['US'];\nif (x()): ?>\n<b>x</b>\n<?php $c = 'US'; endif;\n{FC}(['filters' => ['countries' => $c]]);\n",
    "a string assigned in an echo tag": f"$c = ['US'];\n?>\n<b><?= $c = 'US' ?></b>\n<?php {FC}(['filters' => ['countries' => $c]]);\n",
    "a string assigned after `and`": f"$c = ['US'];\n?>\n<b>x</b>\n<?php x() and $c = 'US';\n{FC}(['filters' => ['countries' => $c]]);\n",
    "a string assigned after `and`, no HTML": f"$c = ['US'];\nx() and $c = 'US';\n{FC}(['filters' => ['countries' => $c]]);\n",
    "the new shape assigned inside a call":
        f"$a = 'now';\n?>\n<b><?= json_encode($a = ['type' => 'now']) ?></b>\n<?php {SUB}($id, ['billing_cycle_anchor' => $a]);\n",
}


@pytest.mark.parametrize("label", sorted(VALUES))
def test_a_value_that_may_already_be_something_else_is_not_rewritten(tmp_path, label):
    plan = plan_v2(tmp_path, {"a.php": H + VALUES[label]})
    assert plan.fixes == [] and [u.why for u in plan.unfixable] == ["unsupported_value"]


def test_html_before_the_first_php_tag_is_still_fine(tmp_path):
    template = f"{PAGE}<?php $intent = {PI}(['{K}' => ['card']]); ?>\n{SECRET}"
    assert outcome(tmp_path, template.replace(K, OLD)) == ("fixed", template.replace(K, NEW))


def test_crlf_line_endings_around_the_tags_survive(tmp_path):
    template = (H + f"{PI}(['{K}' => ['card']]);\n?>\n<b>x</b>\n<?php\necho 1;\n").replace("\n", "\r\n")
    assert outcome(tmp_path, template.replace(K, OLD)) == ("fixed", template.replace(K, NEW))


# --- refused: a tag PHP may or may not take as code -------------------------------------

CALL = f"{PI}(['{OLD}' => ['card']]);\n"
UNCERTAIN_TAGS = {
    "a short tag after the call": CALL + "?>\n<? $x = 1; ?>\n",
    "a short tag that reopens PHP": CALL + "?>\n<b>x</b>\n<? echo 1;\n",
    "a short tag before the first PHP tag": None,  # built below: it has no leading ``<?php``
    "an open tag with no space after it": CALL + "?>\n<?phpecho 1; ?>\n",
    "an open tag before a form feed": CALL + "?>\n<b>x</b>\n<?php\f echo 1;\n",
    "an open tag before a no-break space": CALL + "?>\n<b>x</b>\n<?php\u00a0echo 1;\n",
    "an ASP tag": CALL + "?>\n<% $x = 1; %>\n",
    "a script tag in PHP": CALL + "?>\n<script language=\"php\"> $x = 1; </script>\n",
    "a script tag in PHP, unquoted and upper case": CALL + "?>\n<SCRIPT LANGUAGE = PHP> $x = 1; </SCRIPT>\n",
    "a lone tag opener at the end of the file": CALL + "?>\n<b>x</b>\n<?",
}
UNCERTAIN_TAGS["a short tag before the first PHP tag"] = "<? $x = 1; ?>\n" + H + CALL


@pytest.mark.parametrize("label", sorted(UNCERTAIN_TAGS))
def test_a_file_with_a_tag_php_may_run_is_refused(tmp_path, label):
    src = UNCERTAIN_TAGS[label]
    src = src if label == "a short tag before the first PHP tag" else H + src
    assert not phplex.lex(src).html_certain(0, len(src))
    assert outcome(tmp_path, src) == ("refused", ["unbounded"])


# --- refused or not attempted: HTML where a variable is followed -------------------------

REFUSED = {
    "HTML between the assignment and the call":
        (f"$p = ['{OLD}' => ['card']];\n?>\n<b>x</b>\n<?php\n{PI}($p);\n", "unbounded"),
    "HTML before the assignment, in the same function":
        (f"function f() {{\n  ?><b>x</b><?php\n  $p = ['{OLD}' => ['card']];\n  return {PI}($p);\n}}\n", "unbounded"),
    "HTML before the assignment, at the top level":
        (f"echo 1;\n?>\n<b>x</b>\n<?php\n$p = ['{OLD}' => ['card']];\n{PI}($p);\n", "unbounded"),
    "a heredoc as well as HTML":
        (f"function f() {{\n  $sql = <<<SQL\n  select 1\n  SQL;\n  $i = {PI}(['{OLD}' => ['card']]);\n  ?><b>x</b><?php\n}}\n", "unbounded"),
    "a helper builds the array, and its caller prints HTML":
        (f"function params() {{\n  return ['{OLD}' => ['card']];\n}}\nfunction f() {{\n  $i = {PI}(params());\n  ?><b>x</b><?php\n}}\n", "unbounded"),
    "array_merge of a literal and a variable, after HTML":
        (f"function f($o) {{\n  ?><b>x</b><?php\n  $p = ['{OLD}' => ['card']];\n  return {PI}(array_merge($p, ['amount' => 1]));\n}}\n", "unbounded"),
    "the whole variable is printed in the page":
        (f"$p = ['{OLD}' => ['card']];\n{PI}($p);\n?>\n<pre><?= json_encode($p) ?></pre>\n", "shared_literal"),
    "the key is read back in the page":
        (f"$p = ['{OLD}' => ['card']];\n{PI}($p);\n?>\n<p><?= $p['{OLD}'][0] ?></p>\n", "shared_literal"),
}


@pytest.mark.parametrize("label", sorted(REFUSED))
def test_html_where_a_variable_is_followed_is_refused(tmp_path, label):
    src, why = REFUSED[label]
    assert outcome(tmp_path, H + src) == ("refused", [why])


NEVER_FIXED = {
    "HTML inside the call's parentheses": f"{PI}( ?><b>x</b><?php ['{OLD}' => ['card']]);\n",
    "HTML between the method and its parentheses": f"$stripe->paymentIntents->create ?><b>x</b><?php (['{OLD}' => ['card']]);\n",
    "HTML in the middle of the call's chain": f"$stripe->paymentIntents ?><b>x</b><?php ->create(['{OLD}' => ['card']]);\n",
    "HTML inside the array literal": f"{PI}(['amount' => 1, ?><b>x</b><?php '{OLD}' => ['card']]);\n",
    "HTML between the key and its value": f"{PI}(['{OLD}' => ?><b>x</b><?php ['card']]);\n",
    "the key written again after the page, for a second call":
        f"$p = ['{OLD}' => ['card']];\n{PI}($p);\n?>\n<b>x</b>\n<?php\n$p['{OLD}'][] = 'link';\n{PI}($p);\n",
    "the variable rebound after the HTML, later in the same loop":
        f"function f($xs) {{\n  $p = ['{OLD}' => ['card']];\n  foreach ($xs as $x) {{\n    {PI}($p);\n    ?><li>x</li><?php\n    $p = $x;\n  }}\n}}\n",
    "the assignment ended by a closing tag instead of a semicolon": f"$p = ['{OLD}' => ['card']] ?>\n<?php {PI}($p);\n",
}


@pytest.mark.parametrize("label", sorted(NEVER_FIXED))
def test_nothing_is_edited(tmp_path, label):
    kind, _ = outcome(tmp_path, H + NEVER_FIXED[label])
    assert kind != "fixed"


# --- the lexer's answer by itself -----------------------------------------------------------

CERTAIN = [
    "<?php echo 1;",
    "<?php echo 1; ?>\n<b>x</b>\n",
    "<html>\n<?php echo 1; ?>\n<p><?= $x ?></p>\n<?php\necho 2;\n",
    "#!/usr/bin/env php\n<?php echo 1;",
    "<?php echo '<? not a tag ?>'; // <? nor here\n/* <% */ ?>\n<b>x</b>",
    "<?php echo 1; ?>\n<script src=\"a.js\"></script>\n<script>var php = 1;</script>\n",
    "<b>no PHP at all</b>\n",
    "",
]


@pytest.mark.parametrize("text", CERTAIN)
def test_tags_every_php_reads_the_same_way(text):
    assert phplex.lex(text).html_certain(0, len(text))


def test_the_same_marks_inside_php_strings_and_comments_are_not_tags():
    text = "<?php $a = '<? echo 1 ?>'; $b = \"<% %>\"; # <script language=php>\n"
    assert phplex.lex(text).html_certain(0, len(text))
