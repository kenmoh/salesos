import csv
import io
from dataclasses import dataclass

from openpyxl import Workbook
from pydantic import BaseModel


class ProductImportFieldGuide(BaseModel):
    header: str
    required: bool
    type: str
    default: str
    accepted_values: str


class ProductImportTemplates(BaseModel):
    csv_url: str
    xlsx_url: str
    currency_code: str
    fields: list[ProductImportFieldGuide]


@dataclass(frozen=True)
class ProductImportField:
    header: str
    required: bool
    value_type: str
    default: str
    accepted_values: str

    def guide(self, currency: str) -> ProductImportFieldGuide:
        return ProductImportFieldGuide(
            header=self.header,
            required=self.required,
            type=self.value_type,
            default=self.default,
            accepted_values=self.accepted_values.format(currency=currency),
        )


@dataclass(frozen=True)
class ProductImportTemplateAsset:
    format: str
    filename: str
    content_type: str
    content: bytes


PRODUCT_IMPORT_FIELDS = (
    ProductImportField(
        "name", True, "Text, 1 to 200 characters after trimming", "Invalid", "Non-empty text"
    ),
    ProductImportField(
        "selling_price",
        True,
        "Nonnegative decimal, at most two decimal places",
        "Invalid",
        "Period decimal in {currency}, without currency symbols or thousands separators",
    ),
    ProductImportField(
        "cost_price",
        False,
        "Nonnegative decimal, at most two decimal places",
        "0",
        "Period decimal in {currency}, without currency symbols or thousands separators",
    ),
    ProductImportField("unit", False, "Text, at most 20 characters", "unit", "Any text"),
    ProductImportField("description", False, "Text, at most 1000 characters", "Empty", "Any text"),
    ProductImportField(
        "category",
        False,
        "Text, at most 80 characters",
        "No category",
        "Name of an existing category in the selected store",
    ),
    ProductImportField(
        "tax_names",
        False,
        "Text, tax names at most 50 characters each",
        "No taxes",
        "Existing active tenant tax names separated by |; multiple names are allowed",
    ),
    ProductImportField(
        "initial_quantity",
        False,
        "Nonnegative decimal, at most two decimal places",
        "0",
        "Period decimal without thousands separators",
    ),
    ProductImportField("reorder_point", False, "Nonnegative integer", "0", "Whole number"),
    ProductImportField("expiry_date", False, "Date in YYYY-MM-DD format", "No expiry date", "YYYY-MM-DD"),
    ProductImportField(
        "expiry_warning_days",
        False,
        "Integer from 0 to 3650; requires expiry_date",
        "No warning",
        "Whole number from 0 to 3650",
    ),
    ProductImportField(
        "block_sale_after_expiry",
        False,
        "Boolean; true requires expiry_date",
        "FALSE",
        "Case insensitive TRUE or FALSE",
    ),
    ProductImportField(
        "auto_calc_tax", False, "Boolean", "FALSE", "Case insensitive TRUE or FALSE"
    ),
)

PRODUCT_IMPORT_HEADERS = tuple(field.header for field in PRODUCT_IMPORT_FIELDS)


def build_product_import_field_guide(currency_code: str) -> list[ProductImportFieldGuide]:
    return [field.guide(currency_code) for field in PRODUCT_IMPORT_FIELDS]


def generate_csv_template() -> bytes:
    output = io.StringIO(newline="")
    csv.writer(output).writerow(PRODUCT_IMPORT_HEADERS)
    return output.getvalue().encode("utf-8")


def generate_xlsx_template() -> bytes:
    workbook = Workbook()
    products = workbook.active
    products.title = "Products"
    products.append(PRODUCT_IMPORT_HEADERS)

    instructions = workbook.create_sheet("Instructions")
    instructions.append(
        ["Header", "Required", "Type and validation", "Blank value", "Accepted values"]
    )
    for field in PRODUCT_IMPORT_FIELDS:
        instructions.append(
            [
                field.header,
                "Yes" if field.required else "No",
                field.value_type,
                field.default,
                field.accepted_values.format(currency="the active tenant currency"),
            ]
        )

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def generate_template_assets() -> tuple[ProductImportTemplateAsset, ...]:
    return (
        ProductImportTemplateAsset(
            format="csv",
            filename="products.csv",
            content_type="text/csv; charset=utf-8",
            content=generate_csv_template(),
        ),
        ProductImportTemplateAsset(
            format="xlsx",
            filename="products.xlsx",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            content=generate_xlsx_template(),
        ),
    )