# Built-in niches: search terms, Instantly campaign and sequence variables.
NICHES = {'paramedical': {'campaign_id': '4760e089-98cc-4b43-a762-bd2706845af3',
                 'terms': {'ostéopathe': ('osteo', 1.0),
                           'kinésithérapeute': ('kine', 1.0),
                           'infirmier libéral': ('infirmier', 1.0),
                           'cabinet infirmier': ('infirmier', 0.6),
                           'masseur kinésithérapeute': ('kine', 0.5),
                           "cabinet d'ostéopathie": ('osteo', 0.5),
                           'infirmière à domicile': ('infirmier', 0.5)},
                 'profiles': {'osteo': {'metier': 'Ostéopathe',
                                        'prestation': 'des ateliers de gestes et postures et des séances de '
                                                      'soins ostéopathiques',
                                        'prestation_bienetre': 'des gestes et postures et des soins '
                                                               'ostéopathiques',
                                        'public_actuel': "celles qui ne viennent qu'au cabinet"},
                              'kine': {'metier': 'Kinésithérapeute',
                                       'prestation': 'des séances de rééducation, de mobilisation douce et '
                                                     'de prévention des chutes',
                                       'prestation_bienetre': 'de la rééducation, de la mobilisation douce '
                                                              'et de la prévention des chutes',
                                       'public_actuel': "celles qui ne viennent qu'au cabinet"},
                              'infirmier': {'metier': 'Infirmier libéral',
                                            'prestation': 'des ateliers de prévention santé et des soins '
                                                          'infirmiers',
                                            'prestation_bienetre': 'de la prévention santé et des soins '
                                                                   'infirmiers',
                                            'public_actuel': 'celles que vous suivez déjà à domicile'}}},
 'coach': {'campaign_id': '2c1f9dbd-78b5-4b86-9d2c-a26e2b42197c',
           'terms': {'coach sportif': ('coach', 1.0),
                     'coach sportif à domicile': ('coach', 0.7),
                     'activité physique adaptée': ('coach', 0.6),
                     'personal trainer': ('coach', 0.5),
                     'préparateur physique': ('coach', 0.5),
                     'coach fitness': ('coach', 0.4)},
           'profiles': {'coach': {'metier': 'Coach sportif',
                                  'prestation': "des séances d'activité physique adaptée, de renforcement "
                                                "musculaire et d'équilibre",
                                  'prestation_bienetre': "de l'activité physique adaptée, du renforcement "
                                                         "musculaire et de l'équilibre",
                                  'public_actuel': "celles qui ne viennent qu'à vos séances"}}}}

# Establishments a practitioner can work in: pushed to a lead list, never to a campaign.
NICHES['etablissements'] = {'campaign_id': None,
 'terms': {'EHPAD': ('ehpad', 1.0),
           'résidence seniors': ('seniors', 1.0),
           'établissement médico-social': ('medicosocial', 1.0),
           'lycée': ('enseignement', 1.0),
           'école privée': ('enseignement', 1.0),
           'entreprise du bâtiment': ('btp', 1.0),
           'siège social entreprise': ('entreprise', 1.0),
           "centre d'affaires": ('entreprise', 1.0),
           'club de sport': ('sport', 1.0)},
 'profiles': {'ehpad': {'type_etablissement': 'EHPAD'},
              'seniors': {'type_etablissement': 'Résidence seniors'},
              'medicosocial': {'type_etablissement': 'Médico-social'},
              'enseignement': {'type_etablissement': 'Enseignement'},
              'btp': {'type_etablissement': 'BTP'},
              'entreprise': {'type_etablissement': 'Entreprise / bureaux'},
              'sport': {'type_etablissement': 'Club sportif'}}}
