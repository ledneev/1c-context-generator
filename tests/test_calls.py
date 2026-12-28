"""Pure, bounded reference extraction on invented BSL."""

import unittest

from onec_context.calls import scan


class CallsTests(unittest.TestCase):
    def test_variables_shadow_common_modules(self) -> None:
        refs = scan(
            """Процедура Тест()
Перем Сервис;
Сервис.Расчет();
Касса = ПолучитьКассу();
Касса.Проверить();
Для Каждого Скидка Из Строки Цикл
    Скидка.Изменить();
КонецЦикла;
КонецПроцедуры""",
            1,
        )
        self.assertEqual(
            [r.path for r in refs.items if r.kind == "dynamic"],
            ["Сервис.Расчет", "Касса.Проверить", "Скидка.Изменить"],
        )
        self.assertEqual([r.path for r in refs.items if r.kind == "call"], ["ПолучитьКассу"])

    def test_mask_strings_comments_directives_and_declarations(self) -> None:
        text = """&После("НеВызов")
Процедура Начало(Знач Имя = "Текст()")
    А = "Нет(""Нет1()"")
    |НеМетод()"; // Модуль.Нет2()
    Если (А <> "") Тогда
        Сделать(Сервис
            .Расчет(), Дата('20010101'));
    КонецЕсли;
КонецПроцедуры
Функция Еще()
    Возврат Сделать();
КонецФункции"""
        refs = scan(text, 21)
        self.assertEqual(
            [(r.path, r.line) for r in refs.items],
            [("Сделать", 26), ("Сервис.Расчет", 26), ("Дата", 27)],
        )
        self.assertFalse(refs.truncated)

    def test_member_chains_are_not_local_calls(self) -> None:
        refs = scan(
            """Procedure Test()
  Service.Make().Invalid(); A[0].Unknown(); New Thing();
  Документы.Проба.Записать(); B = Catalogs.Box.EmptyRef();
  Выполнить("НеНадо()"); Execute("Unknown()");
  Foo(); FOO(); // bar()
EndProcedure""",
            1,
        )
        self.assertEqual(
            [x.path for x in refs.items if x.kind == "call"],
            ["Service.Make", "Документы.Проба.Записать", "Catalogs.Box.EmptyRef", "Foo"],
        )
        self.assertEqual(
            [x.path for x in refs.items if x.kind == "object"],
            ["Документы.Проба", "Catalogs.Box"],
        )
        self.assertEqual(len([x for x in refs.items if x.kind == "dynamic"]), 4)

    def test_limit_with_many_distinct_calls(self) -> None:
        refs = scan("\n".join(f"F{i}();" for i in range(5000)), 1)
        self.assertTrue(refs.truncated)
        self.assertLessEqual(len(refs.items), 512)
