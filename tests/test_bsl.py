"""All source strings are invented here. Never load a local configuration in unit tests."""

import unittest

from onec_context.bsl import MAX_DEPTH, MAX_LINE, Edit, Method, Scanner


def scan(
    text: str, step: int = 1024
) -> tuple[list[Method], list[tuple[int, str]], list[Edit], int]:
    methods: list[Method] = []
    issues: list[tuple[int, str]] = []
    edits: list[Edit] = []
    stream = Scanner(methods.append, lambda pos, code: issues.append((pos, code)), edits.append)
    for i in range(0, len(text), step):
        stream.feed(text[i : i + step])
    return methods, issues, edits, stream.finish()


class Declarations(unittest.TestCase):
    def test_multiline_default_keeps_spaces_before_newline_and_export_boundary(self) -> None:
        text = 'Procedure Example(P = "text  \n|phrase", Q=2) Export\nEndProcedure\n'
        methods, issues, _, _ = scan(text, 1)
        self.assertEqual(issues, [])
        self.assertEqual(methods[0].params[0].default, '"text  \n|phrase"')
        self.assertEqual(methods[0].params[1].default, "2")
        self.assertEqual(methods[0].header, text.split("\nEndProcedure")[0])
        self.assertTrue(methods[0].exported)

    def test_variable_context_is_not_a_method_annotation(self) -> None:
        methods, issues, _, _ = scan(
            "&НаКлиенте\nПерем Тест;\n&AtServer\nVar Foo;\nProcedure A()\nEndProcedure"
        )
        self.assertEqual(issues, [])
        self.assertEqual(methods[0].annotations, ())

    def test_context_directive_inside_condition_is_not_unconditional(self) -> None:
        methods, issues, _, _ = scan(
            "#If Test Then\n&AtServer\n#EndIf\nProcedure A()\nEndProcedure"
        )
        self.assertEqual(methods[0].annotations[0].conditions, ("#If Test Then",))
        self.assertIsNone(methods[0].context)
        self.assertTrue(methods[0].partial)
        self.assertIn((2, "conditional_annotation"), issues)

    def test_duplicate_context_preserves_both_locations(self) -> None:
        methods, issues, _, _ = scan(
            "&AtServer\n// comment\n&НаСервере\nProcedure A()\nEndProcedure"
        )
        self.assertEqual(methods[0].context, "server")
        self.assertEqual([a.line for a in methods[0].annotations], [1, 3])
        self.assertIn((1, "duplicate_context"), issues)

    def test_edit_directive_between_literal_continuations(self) -> None:
        methods, issues, edits, _ = scan(
            'Procedure A()\nText = "x\n|#Вставка\n'
            '#Вставка\n|EndProcedure\n#КонецВставки\n|z";\nEndProcedure\n'
        )
        self.assertEqual(issues, [])
        self.assertEqual(edits, [Edit("insert", 4, 6, 1)])
        self.assertEqual(methods[0].end, 8)

    def test_end_after_statement_and_single_line(self) -> None:
        methods, issues, _, _ = scan(
            'Procedure A()\nPrint("x; EndProcedure"); // EndProcedure\n'
            'Print("x"); EndProcedure // real\n'
            "Функция СинтетикаОднойСтроки() Экспорт Возврат 1; КонецФункции\n"
        )
        self.assertEqual(issues, [])
        self.assertEqual([(m.line, m.end) for m in methods], [(1, 3), (4, 4)])
        self.assertEqual(methods[1].header, "Функция СинтетикаОднойСтроки() Экспорт")

    def test_split_anywhere_bilingual(self) -> None:
        text = (
            "#Если Сервер Тогда\r\n"
            "&НаСервереБезКонтекста // annotation\r\n"
            "аСиНх Функция УчебнаяПроба(\n"
            '  Знач Первый = "а, ""б"" // ()", // ignore )\r'
            "  Второй = Неопределено)\n"
            "Экспорт // comment\n"
            "    Возврат Первый;\n"
            "КонецФункции\n"
            "#Иначе\r\n"
            "&AtClient\n"
            "Async Procedure SyntheticOne(Val P, Q = False) Export\n"
            "EndProcedure\n"
            "#КонецЕсли"
        )
        result = scan(text)
        for size in (1, 2, 11, 64):
            self.assertEqual(scan(text, size), result)
        methods, issues, edits, lines = result
        self.assertEqual((issues, edits, lines), ([], [], 13))
        first, second = methods
        self.assertEqual((first.kind, first.name), ("function", "УчебнаяПроба"))
        self.assertEqual((first.line, first.header_end, first.end), (3, 6, 8))
        self.assertTrue(first.exported and first.async_)
        self.assertFalse(first.partial)
        self.assertEqual(first.context, "server_no_context")
        self.assertEqual(first.conditions, ("#Если Сервер Тогда",))
        self.assertEqual(first.annotations[0].line, 2)
        self.assertNotIn("Возврат", first.header)
        self.assertEqual(len(first.params), 2)
        self.assertEqual(first.params[0].default, '"а, ""б"" // ()"')
        self.assertTrue(first.params[0].by_value)
        self.assertEqual(first.params[1].name, "Второй")
        self.assertEqual(second.kind, "procedure")
        self.assertEqual(second.context, "client")
        self.assertEqual(second.params[1].default, "False")
        self.assertTrue(second.async_ and second.exported)
        self.assertIn("#Иначе", second.conditions[0])
        self.assertEqual((second.line, second.header_end, second.end), (11, 11, 12))

    def test_literals_comments_and_body_do_not_become_declarations(self) -> None:
        text = (
            "// Процедура Ложная()\n"
            'Text = "escaped ""//""\n'
            "  |Procedure Pretend()\n"
            "  |EndProcedure\n"
            '  |&Before(""Another"")\n'
            '  |#If Client Then"; // done\n'
            "Function RealOne()\n"
            '  Line = "//""EndFunction""";\n'
            "  // EndFunction\n"
            "EndFunction // actual end\n"
        )
        methods, issues, _, count = scan(text, 3)
        self.assertEqual(count, 10)
        self.assertEqual(issues, [])
        self.assertEqual([m.name for m in methods], ["RealOne"])
        self.assertEqual((methods[0].annotations, methods[0].end), ((), 10))
        self.assertFalse(methods[0].exported)

    def test_annotations_edit_ranges_and_conditions(self) -> None:
        text = (
            "#If Client Then\n#If Debug Then\n"
            "&AtClientAtServerNoContext\n"
            '&ChangeAndValidate(\n "Earlier")\n'
            "Procedure MockHook()\n"
            "#Вставка\n// new\n#КонецВставки\n"
            "#Delete\n// old\n#EndDelete\n"
            "EndProcedure\n#EndIf\n#ElseIf Other Then\n"
            '&После("Цель")\n'
            "Процедура ПослеПримера()\nКонецПроцедуры\n#EndIf\n"
        )
        methods, issues, edits, _ = scan(text, 2)
        self.assertEqual(issues, [])
        self.assertEqual(edits, [Edit("insert", 7, 9, 6), Edit("delete", 10, 12, 6)])
        self.assertEqual(len(methods[0].conditions), 2)
        self.assertEqual(methods[0].context, "client_server_no_context")
        ann = methods[0].annotations[1]
        self.assertEqual((ann.kind, ann.target, ann.line), ("change_and_validate", "Earlier", 4))
        self.assertEqual(methods[1].annotations[0].kind, "after")
        self.assertIn("#ElseIf Other Then", methods[1].conditions[0])

    def test_unreliable_declarations_have_no_fabricated_end(self) -> None:
        methods, issues, _, _ = scan(
            "Function A()\nProcedure B()\nEndFunction\n"
            "&AtClient\n&AtServer\nProcedure C()\nEndProcedure\nProcedure D()"
        )
        self.assertEqual([m.end for m in methods], [None, None, 7, None])
        self.assertTrue(all(m.partial for m in methods))
        self.assertIn((4, "multiple_contexts"), issues)
        self.assertIn((8, "missing_end"), issues)

    def test_recover_after_damaged_header_directive_and_annotation(self) -> None:
        methods, issues, _, _ = scan(
            "Процедура Неверная(\n#КонецЕсли\n"
            "&Before(23)\nProcedure Hook()\nEndProcedure\n"
            "#Unknown\n#If Debug Then\nFunction Good()\nEndFunction\n"
        )
        self.assertEqual([m.name for m in methods], ["Hook", "Good"])
        self.assertTrue(methods[0].partial)
        self.assertIsNone(methods[0].annotations[0].target)
        self.assertTrue(
            {
                "invalid_header",
                "invalid_annotation",
                "unexpected_branch",
                "unknown_directive",
                "open_condition",
            }
            <= {x[1] for x in issues}
        )

    def test_long_lines_and_deep_nesting_are_bounded(self) -> None:
        text = "a" * (MAX_LINE * 4) + "\r\nProcedure Next()\nEndProcedure\r"
        methods, issues, _, n = scan(text, 11)
        self.assertEqual((len(methods), methods[0].line, n), (1, 2, 3))
        self.assertEqual(issues, [(1, "line_limit")])
        _, issues, _, _ = scan("#If X Then\n" * (MAX_DEPTH + 3))
        self.assertIn("condition_limit", {e for _, e in issues})
        self.assertEqual(scan(""), ([], [], [], 0))
        self.assertEqual(scan("\r\n\r\n", 1)[3], 2)

    def test_no_result_retains_body_or_loses_compilation_variants(self) -> None:
        text = (
            "#If Test Then\nProcedure A()\n#Else\nProcedure A(Arg)\n#EndIf\n"
            '    Message("synthetic body");\nEndProcedure\n'
        )
        methods, issues, _, _ = scan(text)
        self.assertEqual(len(methods), 2)
        self.assertIsNone(methods[0].end)
        self.assertTrue(issues)
        self.assertNotIn("synthetic body", repr(methods))
        self.assertNotEqual(methods[0].conditions, methods[1].conditions)
