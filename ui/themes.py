# -*- coding: utf-8 -*-
"""
ui/themes.py — Feuilles de style QSS Windows 11 Fluent (Clair & Sombre, police Segoe UI).
"""

from __future__ import annotations

LIGHT_QSS = """
QWidget {
    font-family: "Segoe UI", sans-serif;
    font-size: 10pt;
    background-color: #F3F4F6;
    color: #111827;
}
QMainWindow, QDialog {
    background-color: #F3F4F6;
}
QPushButton {
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #1D4ED8;
}
QPushButton:disabled {
    background-color: #9CA3AF;
}
QPushButton[secondary="true"] {
    background-color: #FFFFFF;
    color: #1F2937;
    border: 1px solid #D1D5DB;
}
QPushButton[secondary="true"]:hover {
    background-color: #F9FAFB;
}
QPushButton[compact="true"] {
    padding: 4px 6px;
    font-weight: 700;
    font-size: 11pt;
}
QLineEdit, QComboBox, QTextEdit, QDateEdit, QSpinBox {
    background-color: #FFFFFF;
    border: 1px solid #D1D5DB;
    border-radius: 6px;
    padding: 5px 8px;
}
QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 6px;
    gridline-color: #E5E7EB;
}
QHeaderView::section {
    background-color: #E5E7EB;
    color: #111827;
    font-weight: 600;
    padding: 6px;
    border: none;
}
QLabel#degradedBanner {
    background-color: #FEF3C7;
    color: #92400E;
    border: 1px solid #F59E0B;
    border-radius: 6px;
    padding: 8px 12px;
    font-weight: 600;
}
"""

DARK_QSS = """
QWidget {
    font-family: "Segoe UI", sans-serif;
    font-size: 10pt;
    background-color: #18181B;
    color: #F4F4F5;
}
QMainWindow, QDialog {
    background-color: #18181B;
}
QPushButton {
    background-color: #3B82F6;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2563EB;
}
QPushButton:disabled {
    background-color: #3F3F46;
    color: #71717A;
}
QPushButton[secondary="true"] {
    background-color: #27272A;
    color: #F4F4F5;
    border: 1px solid #3F3F46;
}
QPushButton[secondary="true"]:hover {
    background-color: #3F3F46;
}
QPushButton[compact="true"] {
    padding: 4px 6px;
    font-weight: 700;
    font-size: 11pt;
}
QLineEdit, QComboBox, QTextEdit, QDateEdit, QSpinBox {
    background-color: #27272A;
    color: #F4F4F5;
    border: 1px solid #3F3F46;
    border-radius: 6px;
    padding: 5px 8px;
}
QTableWidget {
    background-color: #27272A;
    alternate-background-color: #1F1F23;
    border: 1px solid #3F3F46;
    border-radius: 6px;
    gridline-color: #3F3F46;
}
QHeaderView::section {
    background-color: #27272A;
    color: #E4E4E7;
    font-weight: 600;
    padding: 6px;
    border: none;
}
QLabel#degradedBanner {
    background-color: #451A03;
    color: #FDE68A;
    border: 1px solid #D97706;
    border-radius: 6px;
    padding: 8px 12px;
    font-weight: 600;
}
"""


def get_stylesheet(dark_mode: bool = False) -> str:
    """Retourne la feuille de style Fluent Windows 11 demandée."""
    return DARK_QSS if dark_mode else LIGHT_QSS
