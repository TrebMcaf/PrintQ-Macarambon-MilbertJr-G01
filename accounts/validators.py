from django.core.validators import RegexValidator

phone_validator = RegexValidator(r"^(?=(?:\D*\d){7})[0-9+\-() ]{7,20}$", "Enter a valid contact number.")
