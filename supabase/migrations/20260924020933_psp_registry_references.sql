-- Local additive-model correction: preserve documented PSP EU reference suffix.
begin;
alter table public.psp_cases drop constraint psp_cases_print_no_check;
alter table public.psp_cases add constraint psp_cases_print_no_check check (print_no ~ '^[0-9]+(-E)?$');
commit;
