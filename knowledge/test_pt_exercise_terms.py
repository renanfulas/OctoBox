"""
ARQUIVO: testes de knowledge/pt_exercise_terms.py.

POR QUE ELE EXISTE:
- fuzzy_match_candidates depende desta traducao pra atravessar o idioma
  entre label_pt (portugues) e o catalogo do MuscleWiki (ingles) — vale
  travar o contrato de alguns termos reais usados nos treinos da Curva.
"""

from django.test import SimpleTestCase

from knowledge.pt_exercise_terms import translate_pt_terms


class TranslatePtTermsTests(SimpleTestCase):
    def test_translates_compound_phrase_over_single_words(self):
        self.assertEqual(translate_pt_terms('Supino reto com barra'), 'bench press barbell')

    def test_translates_equipment_and_movement(self):
        self.assertEqual(translate_pt_terms('Rosca direta com barra'), 'bicep curl barbell')

    def test_strips_portuguese_prepositions_as_noise(self):
        self.assertEqual(translate_pt_terms('Remada sentada no cabo'), 'row seated cable')

    def test_translates_assisted_and_reverse_modifiers(self):
        self.assertEqual(translate_pt_terms('Puxada na barra fixa assistida'), 'pull up assisted')
        self.assertIn('reverse fly', translate_pt_terms('Crucifixo invertido na máquina'))

    def test_leaves_unknown_words_untouched(self):
        self.assertEqual(translate_pt_terms('Exercicio xyz desconhecido'), 'exercicio xyz desconhecido')

    def test_is_a_no_op_on_pure_english_query(self):
        self.assertEqual(translate_pt_terms('Barbell Bench Press'), 'barbell bench press')

    def test_strips_accents_before_matching(self):
        self.assertIn('hip thrust', translate_pt_terms('Elevação pélvica com barra'))
