# Query results

## Source coverage (01_source_coverage.rq)

How many countries each combination of sources describes after integration on the shared ISO3 IRI.

| worldBank | factbookCsv | citiesDb | countries |
|---|---|---|---|
| true | true | true | 209 |
| false | true | true | 14 |
| false | false | true | 11 |
| true | false | true | 5 |
| false | false | false | 2 |
| true | false | false | 2 |
| false | true | false | 1 |
| true | true | false | 1 |

## Name variants resolved to one country (02_name_variants.rq)

Shows the different names the three sources use for the same country, now joined under one IRI.

| iso3 | worldBankName | otherNames |
|---|---|---|
| CIV | Cote d'Ivoire | Côte d’Ivoire |
| COD | Congo, Dem. Rep. | Congo (Kinshasa) |
| COG | Congo, Rep. | Congo, Repub. of the | Congo (Brazzaville) |
| CZE | Czechia | Czech Republic |
| KOR | Korea, Rep. | Korea, South |
| LAO | Lao PDR | Laos |
| MMR | Myanmar | Burma |
| PRK | Korea, Dem. People's Rep. | Korea, North |
| SWZ | Eswatini | Swaziland |
| TLS | Timor-Leste | East Timor |
| TUR | Turkiye | Turkey |

## Capital city consistency (World Bank XML vs cities database) (03_capital_consistency.rq)

Countries where the capital named in the World Bank XML is not written the same way as a capital in the cities database. Each case is labelled as a spelling difference (accents or punctuation only) or a different name. fn:nameKey is a custom function (sparql_functions.py).

| iso3 | worldBankCapital | databaseCapitals | difference |
|---|---|---|---|
| ALB | Tirane | Tirana | different name |
| GUM | Agana | Hagåtña | different name |
| MMR | Naypyidaw | Nay Pyi Taw | Rangoon | different name |
| MNP | Saipan | Capitol Hill | different name |
| NRU | Yaren District | Yaren | different name |
| PLW | Koror | Ngerulmud | different name |
| UKR | Kiev | Kyiv | different name |
| USA | Washington D.C. | Washington | different name |
| ATG | Saint John's | Saint John’s | accents or punctuation only |
| BRA | Brasilia | Brasília | accents or punctuation only |
| CMR | Yaounde | Yaoundé | accents or punctuation only |
| COL | Bogota | Bogotá | accents or punctuation only |
| CRI | San Jose | San José | accents or punctuation only |
| FRO | Torshavn | Tórshavn | accents or punctuation only |
| GRD | Saint George's | Saint George’s | accents or punctuation only |
| ISL | Reykjavik | Reykjavík | accents or punctuation only |
| NCL | Noum'ea | Nouméa | accents or punctuation only |
| PRY | Asuncion | Asunción | accents or punctuation only |
| STP | Sao Tome | São Tomé | accents or punctuation only |
| TCD | N'Djamena | N’Djamena | accents or punctuation only |
| TGO | Lome | Lomé | accents or punctuation only |
| TON | Nuku'alofa | Nuku‘alofa | accents or punctuation only |
| TTO | Port-of-Spain | Port of Spain | accents or punctuation only |
| YEM | Sana'a | Sanaa | accents or punctuation only |

## Population consistency (World Bank 2024 vs Factbook CSV) (04_population_consistency.rq)

Compares the two population figures for each country and flags ratios outside 0.9 to 2.2, the range expected for roughly two decades of change.

| iso3 | name | factbook | worldBank2024 | ratioRounded |
|---|---|---|---|---|
| BTN | Bhutan | 2279723.0 | 791524 | 0.35 |
| MNP | Northern Mariana Islands | 82459.0 | 44278 | 0.54 |
| MDA | Moldova | 4466706.0 | 2402306 | 0.54 |
| MHL | Marshall Islands | 60422.0 | 37548 | 0.62 |
| ALB | Albania | 3581655.0 | 2377128 | 0.66 |
| SRB | Serbia | 9396411.0 | 6586476 | 0.7 |
| BIH | Bosnia and Herzegovina | 4498976.0 | 3164253 | 0.7 |
| ERI | Eritrea | 4786994.0 | 3535603 | 0.74 |
| LTU | Lithuania | 3585906.0 | 2888278 | 0.81 |
| ASM | American Samoa | 57794.0 | 46765 | 0.81 |
| UKR | Ukraine | 46710816.0 | 37860221 | 0.81 |
| PRI | Puerto Rico (US) | 3927188.0 | 3202521 | 0.82 |
| TUV | Tuvalu | 11810.0 | 9646 | 0.82 |
| GEO | Georgia | 4661473.0 | 3812518 | 0.82 |
| LVA | Latvia | 2274735.0 | 1866124 | 0.82 |
| VCT | St. Vincent and the Grenadines | 117848.0 | 100616 | 0.85 |
| ROU | Romania | 22303552.0 | 19051804 | 0.85 |
| PLW | Palau | 20579.0 | 17695 | 0.86 |
| HRV | Croatia | 4494749.0 | 3866200 | 0.86 |
| BGR | Bulgaria | 7385367.0 | 6441421 | 0.87 |
| BLR | Belarus | 10293011.0 | 9132629 | 0.89 |
| MKD | North Macedonia | 2050554.0 | 1824359 | 0.89 |
| NRU | Naoero | 13287.0 | 11947 | 0.9 |
| TCA | Turks and Caicos Islands | 21152.0 | 46535 | 2.2 |
| BHR | Bahrain | 698585.0 | 1588670 | 2.27 |
| DJI | Djibouti | 486530.0 | 1168722 | 2.4 |
| AGO | Angola | 12127071.0 | 37885849 | 3.12 |
| QAT | Qatar | 885359.0 | 2857822 | 3.23 |
| GNQ | Equatorial Guinea | 540109.0 | 1892516 | 3.5 |
| PSE | West Bank and Gaza | 1428757.0 | 5289152 | 3.7 |
| ARE | United Arab Emirates | 2602713.0 | 10986400 | 4.22 |

## Duplicate observations (05_duplicate_observations.rq)

Finds a country with more than one value for the same indicator from the same source.

| iso3 | indicatorName | source | values | total |
|---|---|---|---|---|
| PSE | GDP per capita as given in the Factbook CSV | http://example.org/cdo/source/factbook-csv | 2 | 1400.0 |
| PSE | Infant mortality (per 1,000 births) | http://example.org/cdo/source/factbook-csv | 2 | 42.55 |
| PSE | Population, total | http://example.org/cdo/source/factbook-csv | 2 | 3889249.0 |

## East African Community profile (06_east_africa_profile.rq)

One question that needs all three sources. Names and 2024 figures come from the World Bank XML, area from the Factbook CSV and the capitals and large cities from the database.

| country | capitals | population2024 | gdpPerCapitaUsd2024 | areaKm2 | peoplePerKm2 | citiesOver250k |
|---|---|---|---|---|---|---|
| Congo, Dem. Rep. | Kinshasa | 109276265 | 693 | 2345410.0 | 47 | 21 |
| Tanzania | Dodoma | 68560157 | 1193 | 945087.0 | 73 | 12 |
| Kenya | Nairobi | 56432944 | 2133 | 582650.0 | 97 | 10 |
| Uganda | Kampala | 50015092 | 1078 | 236040.0 | 212 | 11 |
| Somalia, Fed. Rep. | Mogadishu | 19009151 | 630 | 637657.0 | 30 | 17 |
| Rwanda | Kigali | 14256567 | 1060 | 26338.0 | 541 | 2 |
| Burundi | Bujumbura | Gitega | 14047786 | 216 | 27830.0 | 505 | 1 |
| South Sudan | Juba | 11943408 |  |  |  | 3 |

## Capital cities found by the reasoner (07_inferred_capitals.rq)

CapitalCity is a defined class. No source states it. The OWL RL reasoner infers each member from the hasCapital link (database) through the inverse property capitalOf. Shown here for low income countries.

| city | country | income |
|---|---|---|
| Kabul | Afghanistan | Low income |
| Ouagadougou | Burkina Faso | Low income |
| Bujumbura | Burundi | Low income |
| Gitega | Burundi | Low income |
| Bangui | Central African Republic | Low income |
| N’Djamena | Chad | Low income |
| Kinshasa | Congo, Dem. Rep. | Low income |
| Asmara | Eritrea | Low income |
| Addis Ababa | Ethiopia | Low income |
| Banjul | Gambia, The | Low income |
| Bissau | Guinea-Bissau | Low income |
| Pyongyang | Korea, Dem. People's Rep. | Low income |
| Monrovia | Liberia | Low income |
| Antananarivo | Madagascar | Low income |
| Lilongwe | Malawi | Low income |
| Bamako | Mali | Low income |
| Maputo | Mozambique | Low income |
| Niamey | Niger | Low income |
| Kigali | Rwanda | Low income |
| Freetown | Sierra Leone | Low income |
| Mogadishu | Somalia, Fed. Rep. | Low income |
| Juba | South Sudan | Low income |
| Khartoum | Sudan | Low income |
| Damascus | Syrian Arab Republic | Low income |
| Kampala | Uganda | Low income |
| Sanaa | Yemen, Rep. | Low income |

## Largest cities in low income countries (08_largest_cities_low_income.rq)

Joins city populations (database) with the income group (World Bank XML) through the shared country IRI.

| city | country | cityPopulation |
|---|---|---|
| Kinshasa | Congo, Dem. Rep. | 16316000 |
| Khartoum | Sudan | 7869000 |
| Addis Ababa | Ethiopia | 5704000 |
| Kabul | Afghanistan | 5333284 |
| Bamako | Mali | 4227569 |
| Ouagadougou | Burkina Faso | 3063271 |
| Sanaa | Yemen, Rep. | 2957000 |
| Mbuji-Mayi | Congo, Dem. Rep. | 2892000 |
| Pyongyang | Korea, Dem. People's Rep. | 2863000 |
| Omdurman | Sudan | 2805396 |

## Area unit check (does the CSV area column really hold square miles?) (09_area_unit_check.rq)

The CSV header says square miles. Earth has about 148.94 million km2 of land (CIA World Factbook). The CSV areas are summed as km2 and as converted square miles. Only one reading can be right.

| countries | totalMillionKm2IfKm2 | totalMillionKm2IfSquareMiles | earthLandMillionKm2 |
|---|---|---|---|
| 226 | 135.797 | 351.711 | 148.94 |

## Copied city populations (data error check) (10_copied_city_populations.rq)

Two or more cities in the same country with exactly the same population of 250,000 or more are very unlikely. Such pairs point to a figure copied from one row to another in the cities database.

| country | population | cities | n |
|---|---|---|---|
| China | 6715559 | Wuxi | Suzhou | 2 |
| Kenya | 4383743 | Kimunyu | Kagira | 2 |
| India | 3198982 | Nagla | Mahuākherāganj | 2 |
| Poland | 2746000 | Pyskowice | Gliwice | Mikołów | Orzesze | Chorzów | Knurów | Ruda Śląska | Świętochłowice | Dąbrowa Górnicza | Radzionków Nowy | Czeladź | Łaziska Górne | Imielin | Zabrze | Sosnowiec | Bieruń | 16 |
| India | 1696694 | Harbatpur | Saundhonwāli | 2 |
| Nigeria | 1500000 | Nneyi-Umuleri | Aguleri | 2 |
| India | 1260078 | Kamalwaganja Gaur | Madanpur | 2 |
| Honduras | 1199136 | Tegucigalpa | Comayagüela | 2 |
| India | 687271 | Kimsar | Sindūri | Amāldu | Jui | 4 |
| India | 622506 | Khatyāri | Chitāi | Dhaulra | 3 |
| Cameroon | 600000 | Garoua | Bafoussam | 2 |
| India | 574840 | Premnagar | Tiparpur | Lachhman Garhi | 3 |
| China | 569000 | Huzhou | Leiyang | 2 |
| India | 552801 | Morbi | 2 |
| India | 483439 | Dewal Thal | Jamtola | 2 |
| China | 470000 | Beian | Fujin | 2 |
| Turkiye | 452157 | Erköklü | Demiryol | 2 |
| India | 397419 | Quilon | Munro Turuttu | Mulangodi | 3 |
| China | 397000 | Xushan | Yuyao | 2 |
| Philippines | 383383 | Cotabato | Buldon | 2 |
| India | 365253 | Korba | Kolga | 2 |
| China | 360000 | Shuanghe | Wudalianchi | Huilong | 3 |
| United Kingdom | 263850 | Harringay | Haringey | 2 |
| Iraq | 254000 | Sab‘ al Būr | Ash Shaţrah | 2 |
| Sudan | 250000 | Singa | Kurmuk | 2 |
