import unittest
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

    def test_usage(self):
        for t in ["Limitim ne kadar kaldı?", "Limit durumu", "kotam doldu mu", "Kalan limitlerim ne"]:
            self.assertEqual(talkflow.classify(t), "usage", t)
        for t in ["şu ağaç hangi tür", "projeye hız limiti ekle ve testleri çalıştır sonra bana rapor ver lütfen"]:
            self.assertNotEqual(talkflow.classify(t), "usage", t)


class UsageSpeechTests(helpers.unittest.TestCase):
    def test_speak(self):
        import datetime, usage
        now = datetime.datetime.fromisoformat("2026-12-19T03:30:00+00:00")
        data = {"five_hour": {"utilization": 7.0, "resets_at": "2026-12-19T05:00:00+00:00"},
                "seven_day": {"utilization": 41.6, "resets_at": "2026-12-24T04:00:00+00:00"}}
        self.assertEqual(usage.speak(data, now),
                         "5 saatlik limit: yüzde 7 dolu, 1 saat 30 dakika sonra sıfırlanıyor. "
                         "Haftalık limit: yüzde 42 dolu, Perşembe saat 07:00'de sıfırlanıyor.")

    def test_unavailable(self):
        import usage
        self.assertEqual(usage.speak({}), usage.UNAVAILABLE)


class JobPhraseTests(helpers.unittest.TestCase):
    def test_approve(self):
        for t in ["Onayla", "onaylıyorum", "Evet onayla", "son işi onayla", "Onay veriyorum"]:
            self.assertEqual(talkflow.classify(t), "approve", t)
        self.assertNotEqual(talkflow.classify("onayla ve README'yi de güncelle"), "approve")

    def test_jobs(self):
        for t in ["Son iş ne durumda?", "kod işi bitti mi", "işim hazır mı"]:
            self.assertEqual(talkflow.classify(t), "jobs", t)
        self.assertIsNone(talkflow.classify("kişisel web sitem nerede yayında"))

    def test_confirm(self):
        for t in ("Evet.", "evet onaylıyorum", "onayla", "tamam yap", "olur", "evet devam et"):
            self.assertIs(talkflow.confirm(t), True, t)
        for t in ("hayır", "yapma", "vazgeçtim", "iptal et", "hayır istemiyorum"):
            self.assertIs(talkflow.confirm(t), False, t)
        for t in ("", "şu ağaç hangi tür", "evet ama önce müziği kapat lütfen bir de"):
            self.assertIsNone(talkflow.confirm(t), t)


class UnfinishedTests(unittest.TestCase):
    def test_unfinished(self):
        for t in ("Proje durumu ve", "bana bir", "şey...", "Bunu yap, ", "kırmızı ya da", "Yani", "çünkü."):
            self.assertTrue(talkflow.is_unfinished(t), t)
        for t in ("Proje ne durumda?", "Evet", "Ben de", "sonra", "", "Saat kaç"):
            self.assertFalse(talkflow.is_unfinished(t), t)
