DROP SCHEMA IF EXISTS cdm CASCADE;
CREATE SCHEMA cdm;
CREATE TABLE cdm.concept (
    concept_id integer PRIMARY KEY, concept_name varchar(255), domain_id varchar(20),
    vocabulary_id varchar(20), concept_class_id varchar(20), concept_code varchar(50));
CREATE TABLE cdm.person (
    person_id bigint PRIMARY KEY, gender_concept_id integer, year_of_birth integer,
    month_of_birth integer, day_of_birth integer, birth_datetime timestamp,
    race_concept_id integer, ethnicity_concept_id integer);
CREATE TABLE cdm.condition_occurrence (
    condition_occurrence_id bigint PRIMARY KEY, person_id bigint, condition_concept_id integer,
    condition_start_date date, condition_source_concept_id integer);

INSERT INTO cdm.concept VALUES
 (0, 'No matching concept', 'Metadata', 'None', 'Undefined', 'No matching concept'),
 (8507, 'MALE', 'Gender', 'Gender', 'Gender', 'M'),
 (8532, 'FEMALE', 'Gender', 'Gender', 'Gender', 'F'),
 (8527, 'White', 'Race', 'Race', 'Race', '5'),
 (8516, 'Black or African American', 'Race', 'Race', 'Race', '3'),
 (38003563, 'Hispanic or Latino', 'Ethnicity', 'Ethnicity', 'Ethnicity', 'Hispanic'),
 (38003564, 'Not Hispanic or Latino', 'Ethnicity', 'Ethnicity', 'Ethnicity', 'Not Hispanic'),
 (1001, 'Lung ca', 'Condition', 'ICD10CM', '4-char', 'C34.1'),
 (1002, 'Lung ca 9', 'Condition', 'ICD9CM', '4-dig', '162.3'),
 (1003, 'Prostate ca', 'Condition', 'ICD10CM', '3-char', 'C61'),
 (1004, 'Breast ca', 'Condition', 'ICD10CM', '5-char', 'C50.911'),
 (1005, 'Melanoma', 'Condition', 'ICD10CM', '4-char', 'C43.5'),
 (1006, 'Breast ca 9', 'Condition', 'ICD9CM', '4-dig', '174.9'),
 (1010, 'Diabetes', 'Condition', 'ICD10CM', '4-char', 'E11.9');

INSERT INTO cdm.person VALUES
 (900000001, 8507, 1950, 1, 1, NULL, 8527, 38003564),
 (900000002, 0, 1960, 5, 5, NULL, 8516, 38003563),
 (900000003, 8532, 1970, 3, 3, '1970-03-03 12:00:00', 8527, 0),
 (900000004, 8507, 1980, 1, 1, NULL, 99999999, 38003564),
 (900000005, 8507, 1990, NULL, NULL, NULL, 8527, 38003564),
 (900000006, 8532, 1975, 6, 15, NULL, 8527, 38003564);

INSERT INTO cdm.condition_occurrence VALUES
 (1, 900000001, 0, '2020-01-01', 1001),
 (2, 900000001, 0, '2010-06-01', 1002),
 (3, 900000002, 0, '2015-05-05', 1003),
 (4, 900000003, 0, '2019-03-03', 1004),
 (5, 900000003, 0, '2018-01-01', 1005),
 (6, 900000004, 0, '1970-01-01', 1001),
 (7, 900000005, 0, '2021-01-01', 1010),
 (8, 900000006, 0, '2000-06-15', 1006);
