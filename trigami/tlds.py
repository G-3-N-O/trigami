"""Top-level domains for the strict web-address rule (build 66, item 20). Shipped with the program, never fetched.

A compact subset of the IANA root zone: country-code domains and the generic domains that cheap or free hosts and phishing pages
favor. Left out on purpose: names that are also common file extensions or code words (py, rs, sh, md, mk, tf, sv, pm, ps, so, mm,
cr, cs, as, do, name, host, work, new, run, show, help, test, build, group, network, ...), so a note naming `config.py`,
`README.md`, `setup.sh`, `Foo.new` or `self.host` is still plain text. `wisdom._TLDS` and the country domains in
`wisdom._STRICT_TLDS` stay as they were; this list only adds to them."""
from __future__ import annotations

# country codes (ISO 3166)
_CC = ("ac ad ae af ag al am ao aq aw ax az ba bb bd bf bg bh bi bj bm bn bo bq bw bz cd cf cg ck cm cu cv cw cx cy dj dm "
 "dz ec ee eg er et fj fk fm fo ga gd ge gf gh gi gm gn gq gr gt gu gw gy hn hr ht hu ie il im iq je jm jo ke kg "
 "kh ki km kn kp kw ky la lb lc li lk lr lt lu lv ly ma mc me mg mh mo mp mq mr mt mu mv mw mz nc nf ng ni nr nu "
 "om pe pf pg pk pn pr pt pw qa ro rw sa si sk sl sr ss sx sy sz tg tj tk tz ug vc ve "
 "vg vi vu wf ye yt zm zw").split()
# generic domains that are abused or cheap; none of them is a common attribute or file name
_GTLD = ("accountant agency airforce apartments auction bargains bayern beer bet bid bike bingo boo boutique broker buzz cab cafe "
         "cam camp capital casino charity cheap christmas click clinic cloud college cricket cruises dance dating date democrat "
         "dental diamonds doctor domains download faith film finance fishing flights football forsale fun gallery gdn gratis gripe "
         "guru haus hiphop hockey horse icu jetzt kaufen kim kiwi lat lawyer lease lgbt life limo link live llc loan loans lol "
         "london ltd luxury men miami mobi moda moe mom monster mortgage motorcycles movie ninja nyc observer onl online ooo "
         "organic page paris party pics pink poker porn pro quest racing realty rehab reise reisen rent review reviews rip "
         "rocks rodeo sarl science scot sex sexy shiksha shop site soy space srl stream sucks surf tel theater tickets tienda "
         "today tokyo top tours trade uno vegas vip vodka vote voto wang webcam website wedding win wtf xxx xyz zip zone").split()

TLDS = frozenset(_CC) | frozenset(_GTLD)
