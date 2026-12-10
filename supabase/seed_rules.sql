insert into public.category_rules(name,keywords,enabled) values
('Reklama',array['reklam','marketing','obchodní sdělení','sponzoring'],true),
('DSA / digitální služby',array['digital services act','dsa','digitální služby','online platform'],true),
('Digitální regulace',array['digitál','kyber','umělá inteligence','ai act','data act','digitální trhy','dma'],true),
('Hazard',array['hazard','loter','sázk','herní'],true),
('Obaly',array['obal','zálohování','zálohový systém'],true),
('Odpady',array['odpad','recykl','skládk'],true),
('Životní prostředí',array['životní prostředí','emise','klima','ovzduší','ochrana přírody','voda'],true),
('Spotřebitel',array['spotřebitel','spotřebitelsk','ochrana zákazníka'],true),
('Potraviny',array['potravin','zeměděl','veterin','krmiv'],true),
('Zdravotnictví',array['zdravot','léčiv','nemocnic','pacient','pojišťovn'],true),
('Tabák / nikotin',array['tabák','nikotin','cigaret','vap','elektronická cigareta'],true),
('Daně',array['daň','daně','dph','spotřební daň','daňový'],true),
('Hospodářství',array['podnikání','hospodář','průmysl','obchod','investic','konkurenceschopnost'],true),
('Média',array['média','mediální','rozhlas','televiz','česká televize','český rozhlas'],true),
('Energetika',array['energet','elektřin','plyn','tepláren','obnovitel','jader'],true),
('Ostatní',array[]::text[],true)
on conflict(name) do update set keywords=excluded.keywords, enabled=excluded.enabled, updated_at=now();
