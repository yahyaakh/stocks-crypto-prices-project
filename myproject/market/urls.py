from django.urls import path

from . import views

# Route names let templates use {% url 'name' %} instead of hard-coded paths.
urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("robots.txt", views.robots_txt, name="robots_txt"),
    path("privacy/", views.privacy, name="privacy"),
    # HTML pages
    path("", views.home, name="home"),
    path("mag7/", views.magnificent7_view, name="mag7"),
    path("etfs/", views.etf, name="etf"),
    path("stocks/", views.stocks_page, name="stocks"),
    # One page per stock (the React overview). These redirect to /live/stock/<SYMBOL>.
    path("stock/", views.stock_lookup, name="stock_lookup"),
    path("stock/<str:symbol>/", views.stock_lookup, name="stock"),
    path("info/", views.stock_lookup),     # retired page: key statistics now on the overview
    path("target/", views.stock_lookup),   # retired page: price targets now on the overview
    path("options/", views.options_lookup, name="options_lookup"),   # -> /live/options/<SYMBOL>
    path("stocknews/", views.stock_news, name="stocknews"),
    path("ipo/", views.stocks_ipo, name="stocks_ipo"),
    path("upside/", views.upside_page, name="upside"),
    path("live/", views.live_watch_view, name="Live"),
    # React Router owns everything under /live/ (e.g. /live/stock/MSFT): serve the same shell.
    path("live/<path:rest>", views.live_watch_view),
    # JSON API
    path("api/indices/", views.api_world_indices, name="api_indices"),
    path("api/crypto/", views.api_crypto, name="api_crypto"),
    path("api/news/", views.api_news, name="api_news"),
    path("api/get-price/", views.api_get_stock_price, name="api_get_price"),
    path("api/symbols/", views.api_symbols, name="api_symbols"),
    path("api/upside/", views.api_upside, name="api_upside"),
    path("api/stocks/<str:symbol>/overview/", views.stock_overview_api, name="stock_overview_api"),
    path("api/stocks/<str:symbol>/ratings/", views.analyst_ratings_api, name="analyst_ratings_api"),
    path("api/stocks/<str:symbol>/history/", views.stock_price_history_api, name="stock_history_api"),
    path("api/stocks/<str:symbol>/options/", views.options_activity_api, name="options_activity_api"),
    path("api/stocks/<str:symbol>/options/all/", views.options_full_api, name="options_full_api"),
    path("api/stocks/<str:symbol>/news/", views.api_company_news, name="api_company_news"),
]
