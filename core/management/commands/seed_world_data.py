from django.core.management.base import BaseCommand
from core.models import Country, Currency, GlobalSetting


COUNTRIES = [
    ("Bangladesh", "BD", "+880"),
    ("United States", "US", "+1"),
    ("United Kingdom", "GB", "+44"),
    ("China", "CN", "+86"),
    ("India", "IN", "+91"),
    ("Germany", "DE", "+49"),
    ("France", "FR", "+33"),
    ("Italy", "IT", "+39"),
    ("Spain", "ES", "+34"),
    ("Canada", "CA", "+1"),
    ("Australia", "AU", "+61"),
    ("Japan", "JP", "+81"),
    ("South Korea", "KR", "+82"),
    ("United Arab Emirates", "AE", "+971"),
    ("Saudi Arabia", "SA", "+966"),
    ("Qatar", "QA", "+974"),
    ("Kuwait", "KW", "+965"),
    ("Malaysia", "MY", "+60"),
    ("Singapore", "SG", "+65"),
    ("Thailand", "TH", "+66"),
    ("Vietnam", "VN", "+84"),
    ("Indonesia", "ID", "+62"),
    ("Turkey", "TR", "+90"),
    ("Netherlands", "NL", "+31"),
    ("Belgium", "BE", "+32"),
    ("Switzerland", "CH", "+41"),
    ("Sweden", "SE", "+46"),
    ("Norway", "NO", "+47"),
    ("Denmark", "DK", "+45"),
    ("Poland", "PL", "+48"),
    ("Brazil", "BR", "+55"),
    ("Mexico", "MX", "+52"),
    ("South Africa", "ZA", "+27"),
    ("Pakistan", "PK", "+92"),
    ("Sri Lanka", "LK", "+94"),
    ("Nepal", "NP", "+977"),
    ("Hong Kong", "HK", "+852"),
    ("Taiwan", "TW", "+886"),
    ("New Zealand", "NZ", "+64"),
    ("Russia", "RU", "+7"),
]

CURRENCIES = [
    ("Bangladeshi Taka", "BDT", "৳"),
    ("US Dollar", "USD", "$"),
    ("Euro", "EUR", "€"),
    ("British Pound", "GBP", "£"),
    ("Chinese Yuan", "CNY", "¥"),
    ("Indian Rupee", "INR", "₹"),
    ("Japanese Yen", "JPY", "¥"),
    ("Canadian Dollar", "CAD", "C$"),
    ("Australian Dollar", "AUD", "A$"),
    ("UAE Dirham", "AED", "د.إ"),
    ("Saudi Riyal", "SAR", "﷼"),
    ("Qatari Riyal", "QAR", "ر.ق"),
    ("Malaysian Ringgit", "MYR", "RM"),
    ("Singapore Dollar", "SGD", "S$"),
    ("Thai Baht", "THB", "฿"),
    ("Vietnamese Dong", "VND", "₫"),
    ("Indonesian Rupiah", "IDR", "Rp"),
    ("Turkish Lira", "TRY", "₺"),
    ("Swiss Franc", "CHF", "CHF"),
    ("Swedish Krona", "SEK", "kr"),
    ("South Korean Won", "KRW", "₩"),
    ("Hong Kong Dollar", "HKD", "HK$"),
    ("Taiwan Dollar", "TWD", "NT$"),
    ("Pakistani Rupee", "PKR", "₨"),
    ("Sri Lankan Rupee", "LKR", "Rs"),
    ("Brazilian Real", "BRL", "R$"),
    ("South African Rand", "ZAR", "R"),
]


class Command(BaseCommand):
    help = "Seeds world countries, currencies, and sets default to Bangladesh / BDT (৳)."

    def handle(self, *args, **options):
        c_created = 0
        for name, code, phone_code in COUNTRIES:
            _, created = Country.objects.get_or_create(
                code=code,
                defaults={'name': name, 'phone_code': phone_code}
            )
            if created:
                c_created += 1

        cur_created = 0
        for name, code, symbol in CURRENCIES:
            _, created = Currency.objects.get_or_create(
                code=code,
                defaults={'name': name, 'symbol': symbol}
            )
            if created:
                cur_created += 1

        bd = Country.objects.filter(code='BD').first()
        bdt = Currency.objects.filter(code='BDT').first()

        setting = GlobalSetting.objects.first()
        if not setting:
            setting = GlobalSetting.objects.create()

        setting.country = bd
        setting.currency = bdt
        setting.default_country = bd.name if bd else 'Bangladesh'
        setting.default_currency = bdt.code if bdt else 'BDT'
        setting.currency_symbol = bdt.symbol if bdt else '৳'
        setting.save()

        self.stdout.write(self.style.SUCCESS(
            f"Done! Added {c_created} countries and {cur_created} currencies. Default set to Bangladesh / BDT (৳)."
        ))