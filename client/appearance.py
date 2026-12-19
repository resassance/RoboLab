import flet as ft

BACKGROUND = ft.Colors.SURFACE_CONTAINER_LOWEST
SURFACE = ft.Colors.SURFACE
SUBTLE = ft.Colors.SURFACE_CONTAINER_HIGH
LINE = ft.Colors.OUTLINE_VARIANT
OUTLINE = ft.Colors.OUTLINE
TEXT = ft.Colors.ON_SURFACE
MUTED = ft.Colors.ON_SURFACE_VARIANT
PRIMARY = ft.Colors.PRIMARY
PRIMARY_TINT = ft.Colors.PRIMARY_CONTAINER
TEAL = ft.Colors.ON_PRIMARY_CONTAINER
TEAL_TINT = ft.Colors.PRIMARY_CONTAINER
AMBER = ft.Colors.TERTIARY
AMBER_TINT = ft.Colors.TERTIARY_CONTAINER
SUCCESS = ft.Colors.SECONDARY
SUCCESS_TINT = ft.Colors.SECONDARY_CONTAINER
ERROR = ft.Colors.ERROR
ERROR_TINT = ft.Colors.ERROR_CONTAINER
DANGER = "#CD2118"
CONTROL_RADIUS = 12
THEME_KEY = "robolab.dark.v1"


def surface_shadow() -> ft.BoxShadow:
    return ft.BoxShadow(blur_radius=14, offset=ft.Offset(0, 4), color="#100E0804")


def app_theme(dark: bool) -> ft.Theme:
    surface = "#232328" if dark else "#FFFCF8"
    ink = "#FBF6EE" if dark else "#221F1D"
    muted = "#C6BEB6" if dark else "#675D56"
    outline = "#938982" if dark else "#AC9C90"
    line = "#48464A" if dark else "#E2D5C8"
    accent = "#FF9952" if dark else "#CB4100"
    buttons = ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=CONTROL_RADIUS),
        padding=ft.Padding.symmetric(horizontal=10),
    )
    return ft.Theme(
        color_scheme=ft.ColorScheme(
            primary=accent,
            on_primary="#22160C" if dark else "#FFFFFF",
            primary_container="#482D1D" if dark else "#FFEBDD",
            on_primary_container="#FFBC82" if dark else "#A73600",
            secondary="#70DEAC" if dark else "#117945",
            on_secondary=surface,
            secondary_container="#173D30" if dark else "#E5F6EA",
            on_secondary_container="#86E8B6" if dark else "#12613B",
            tertiary="#FFD185" if dark else "#87500A",
            on_tertiary=surface,
            tertiary_container="#463519" if dark else "#FFF1D6",
            on_tertiary_container="#FFDBA1" if dark else "#814900",
            surface=surface,
            on_surface=ink,
            on_surface_variant=muted,
            outline=outline,
            outline_variant=line,
            surface_container_lowest="#161619" if dark else "#FAF5EE",
            surface_container_low=surface,
            surface_container=surface,
            surface_container_high="#303035" if dark else "#F2EAE1",
            surface_container_highest="#454348" if dark else "#E8DDD0",
            error="#FF9C95" if dark else "#A01C18",
            error_container="#4D2225" if dark else "#FFE8E6",
            on_error_container="#FFB4AD" if dark else "#921F19",
        ),
        divider_color=line,
        input_decoration_theme=ft.InputDecorationTheme(
            filled=True,
            fill_color=surface,
            border=ft.OutlineInputBorder(
                border_radius=CONTROL_RADIUS, side=ft.BorderSide(1, outline)
            ),
        ),
        text_theme=ft.TextTheme(body_medium=ft.TextStyle(size=15, color=ink)),
        button_theme=ft.ButtonTheme(style=buttons),
        filled_button_theme=ft.FilledButtonTheme(style=buttons),
        outlined_button_theme=ft.OutlinedButtonTheme(style=buttons),
        text_button_theme=ft.TextButtonTheme(style=buttons),
        icon_button_theme=ft.IconButtonTheme(style=buttons),
        segmented_button_theme=ft.SegmentedButtonTheme(style=buttons),
        dialog_theme=ft.DialogTheme(
            bgcolor=surface,
            shape=ft.RoundedRectangleBorder(radius=10),
            title_text_style=ft.TextStyle(size=22, color=ink, weight=ft.FontWeight.W_700),
        ),
    )


def button_row(*controls: ft.Control, spacing: float = 8) -> ft.Row:
    for control in controls:
        control.expand = 1
    return ft.Row(list(controls), spacing=spacing)
