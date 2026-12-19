import helpers
import talkflow


class ClassifyTests(helpers.unittest.TestCase):
    def test_end_phrases(self):
        for t in ["Hayır.", "hayır teşekkürler", "Yok", "yok sağ ol", "Tamam", "Tamam, teşekkürler!",
                  "Şimdilik bu kadar", "Kapat", "Görüşürüz", "Çok teşekkür ederim", "İyi geceler", "Bitti"]:
            self.assertEqual(talkflow.classify(t), "end", t)

    def test_yes(self):
        for t in ["Evet", "evet var", "Olur."]:
            self.assertEqual(talkflow.classify(t), "yes", t)

    def test_real_requests(self):
        for t in ["Tamam, şunu da ekle", "hayır onu değil diğerini yap", "bu kadar mı sürüyor",
                  "şu ağaç hangi tür", "yok bir şey daha var", "Merhaba nasılsın"]:
            self.assertIsNone(talkflow.classify(t), t)
