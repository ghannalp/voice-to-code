import helpers
import pronounce


class RespellTests(helpers.unittest.TestCase):
    def test_trial_sentence(self):
        # The sentence the user listened to and approved on 2026-12-19.
        self.assertEqual(pronounce.respell("Voice to code projesinde Brain servisine onay eklendi."),
                         "Vois tu kod projesinde Breyn servisine onay eklendi.")

    def test_terms_with_suffixes(self):
        self.assertEqual(pronounce.respell("GitHub'a pushlandı, pull request açıldı."),
                         "GitHab'a puşlandı, pull rikuest açıldı.")
        self.assertEqual(pronounce.respell("Steam Deck'te docker yok, distrobox var."),
                         "Steym Dek'te dokır yok, distrobaks var.")
        self.assertEqual(pronounce.respell("commitledim, branchte duruyor"),
                         "komitledim, brençte duruyor")

    def test_longest_match_first(self):
        self.assertEqual(pronounce.respell("Claude Code çalışıyor, Claude cevap verdi."),
                         "Klod Kod çalışıyor, Klod cevap verdi.")

    def test_no_partial_words(self):
        # Not a stem: must not touch words that merely start with the term.
        for t in ["brainstorm yaptık", "serverless", "pythonic", "decker"]:
            self.assertEqual(pronounce.respell(t), t)
        # Term in the middle of a word.
        self.assertEqual(pronounce.respell("autopush"), "autopush")

    def test_whitespace_inside_terms(self):
        self.assertEqual(pronounce.respell("pull\nrequest"), "pull rikuest")

    def test_turkish_letters_untouched(self):
        t = "Işık, İstanbul, ılık, iğne, şu ağaç hangi tür?"
        self.assertEqual(pronounce.respell(t), t)

    def test_capitalized_i(self):
        self.assertEqual(pronounce.respell("iPhone'dan"), "ayfon'dan")
        self.assertEqual(pronounce.respell("IPhone"), "Ayfon")


class CleanTests(helpers.unittest.TestCase):
    def test_markdown_and_urls(self):
        self.assertEqual(pronounce.clean("**Bitti.** Ayrıntı: https://github.com/x/y/pull/1"),
                         "Bitti. Ayrıntı: bağlantı")

    def test_code_block(self):
        self.assertEqual(pronounce.clean("Şunu ekledim:\n```py\nx = 1\n```\nTamam."),
                         "Şunu ekledim:\n kod örneği \nTamam.")


class SentenceTests(helpers.unittest.TestCase):
    def test_split(self):
        self.assertEqual(pronounce.sentences("Tamam, hallettim. Başka bir şey var mı? Evet!"),
                         ["Tamam, hallettim.", "Başka bir şey var mı?", "Evet!"])

    def test_numbers_and_newlines(self):
        self.assertEqual(pronounce.sentences("Sıcaklık 3.5 derece.\n\nYarın yağmur var"),
                         ["Sıcaklık 3.5 derece.", "Yarın yağmur var"])

    def test_empty(self):
        self.assertEqual(pronounce.sentences("  \n "), [])

    def test_pipeline(self):
        self.assertEqual(pronounce.for_speech("İş bitti. **GitHub**'a gönderildi: https://x.y/z"),
                         ["İş bitti.", "GitHab'a gönderildi: bağlantı"])


if __name__ == "__main__":
    helpers.unittest.main()
