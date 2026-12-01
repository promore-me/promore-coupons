# Store logos for the public coupons page

Mirrored, optimized 104×104 PNG thumbnails of the DCM/HasOffers brand images used on
https://www.promore.me/p/discount-codes.html

They live here because `media.go2speed.org` is on EasyList (`||go2speed.org^`) and Safari
content blockers hide the original hotlinked logos as empty white squares.

The coupons generator (`fetch_coupons.py` on the box) points `<img src>` at:

`https://raw.githubusercontent.com/promore-me/promore-coupons/main/img/store-logos/<id>-<slug>.png`

When a new store appears, add its PNG here (same naming) and update `logo-cdn-manifest.json`
in the coupons build folder. Do not put tracking scripts in this folder. Do not edit
`.github/workflows` or the `tg-state` branch for logo updates.
